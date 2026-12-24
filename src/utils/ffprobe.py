"""
FFprobe utility for detecting audio/video codecs and format information.

This module provides functions to inspect media files using ffprobe and return
structured information about their codecs, streams, and formats.
"""

import json
import logging
import os
import shutil
import subprocess
import threading
from datetime import datetime
from typing import Optional, Dict, Any

from src.utils.ffmpeg_utils import decode_ffmpeg_output
from src.utils.log_filters import loggable_error, loggable_path
from src.utils.media_input import MEDIA_INPUT

logger = logging.getLogger(__name__)

# Every valid WebM/Matroska file begins with this 4-byte EBML magic. A browser
# MediaRecorder can occasionally hand us a .webm whose header is not at the
# front (chunk-assembly artifact — see try_repair_malformed_webm / issue #340).
_EBML_MAGIC = b'\x1a\x45\xdf\xa3'


class FFProbeError(Exception):
    """Raised when ffprobe fails to analyze a file."""
    pass


class FFProbeTimeoutError(FFProbeError):
    """Raised when ffprobe runs past its timeout.

    A timeout says nothing about the input (a large MP4 with its index at the
    end can take long to probe), unlike a file ffprobe cannot read.
    """
    pass


class FFProbeNotFoundError(FFProbeError):
    """Raised when the ffprobe executable is not found."""
    pass


class ProbeData(dict):
    """The JSON object ffprobe printed, plus its warning log on stderr.

    The mapping holds exactly the keys ffprobe returned, so comparisons and
    JSON serialization match a plain dict. ``stderr`` carries the decoded
    log of the same run, where ffprobe writes its duration-estimate warning.
    """

    __slots__ = ('stderr',)

    def __init__(self, *args, stderr: str = '', **kwargs):
        super().__init__(*args, **kwargs)
        self.stderr = stderr


class CodecInfo(dict):
    """Codec information derived from one raw ffprobe payload.

    The mapping holds exactly the codec fields, so comparisons and JSON
    serialization match a plain dict. ``probe_data`` is the raw payload it
    was read from, ``repaired`` marks a probe of a repaired file.
    """

    __slots__ = ('probe_data', 'repaired')

    def __init__(self, *args, probe_data: Optional[Dict[str, Any]] = None,
                 repaired: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.probe_data = probe_data
        self.repaired = repaired


def has_audio_stream(codec_info: Dict[str, Any]) -> bool:
    """True when the probed file has at least one audio stream."""
    return bool(codec_info.get('has_audio') or codec_info.get('audio_codec'))


def probe_rejected_input(error: FFProbeError) -> bool:
    """True when ffprobe ran to completion and could not read the file.

    A timeout or a missing ffprobe says nothing about the file itself.
    """
    return not isinstance(error, (FFProbeTimeoutError, FFProbeNotFoundError))


def probe(filename: str, cmd: str = 'ffprobe', timeout: Optional[int] = None) -> Dict[str, Any]:
    """
    Run ffprobe on the specified file and return a JSON representation of the output.

    Args:
        filename: Path to the media file to probe
        cmd: Command to use (default: 'ffprobe')
        timeout: Optional timeout in seconds

    Returns:
        Dictionary containing streams and format information

    Raises:
        FFProbeError: if ffprobe returns a non-zero exit code
    """
    args = [cmd, '-show_format', '-show_streams', '-of', 'json', *MEDIA_INPUT, filename]
    p = None

    # Always bound the probe: a caller that passes no explicit timeout still
    # must not be able to hang a worker forever on a stalled/adversarial file.
    if timeout is None:
        try:
            timeout = max(10, int(os.getenv('FFPROBE_TIMEOUT_SECONDS', '60')))
        except (TypeError, ValueError):
            timeout = 60

    try:
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = p.communicate(timeout=timeout)
        
        if p.returncode != 0:
            error_msg = decode_ffmpeg_output(err)
            raise FFProbeError(f'ffprobe failed: {error_msg}')

        # ffprobe copies metadata tag values into its JSON as raw bytes, so
        # the output is not guaranteed to be valid UTF-8 (e.g. GBK ID3 tags).
        parsed = json.loads(decode_ffmpeg_output(out))
        if isinstance(parsed, dict):
            return ProbeData(parsed, stderr=decode_ffmpeg_output(err))
        return parsed
    except subprocess.TimeoutExpired:
        if p:
            p.kill()
        raise FFProbeTimeoutError(f'ffprobe timed out after {timeout} seconds')
    except FileNotFoundError:
        raise FFProbeNotFoundError('ffprobe command not found. Please ensure ffmpeg is installed.')
    except json.JSONDecodeError as e:
        raise FFProbeError(f'Failed to parse ffprobe output: {e}')


def mp3_duration_is_estimated(filename: str, timeout: Optional[int] = None) -> bool:
    """
    Detect MP3 files whose duration ffmpeg has to estimate from bitrate,
    i.e. files missing a Xing/Info/VBRI header. Chromium-based browsers
    stutter when seeking/playing such files (issue #325).

    Runs ffprobe at warning loglevel and checks stderr for the demuxer's
    "Estimating duration from bitrate" warning — the same signal ffmpeg
    itself uses, so it stays authoritative across container quirks.

    Args:
        filename: Path to the MP3 file to check
        timeout: Optional timeout in seconds

    Returns:
        True if the duration is estimated (header missing), False otherwise.
        Returns False on any probe failure — callers treat this as a
        best-effort repair hint, never a hard gate.
    """
    if timeout is None:
        try:
            timeout = max(10, int(os.getenv('FFPROBE_TIMEOUT_SECONDS', '60')))
        except (TypeError, ValueError):
            timeout = 60

    args = ['ffprobe', '-v', 'warning', '-show_format', '-of', 'json', *MEDIA_INPUT, filename]
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            timeout=timeout,
        )
        if result.returncode != 0:
            return False
        return 'Estimating duration from bitrate' in decode_ffmpeg_output(result.stderr)
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
        logger.warning(f"Could not check MP3 duration header for {loggable_path(filename)}: {loggable_error(e, filename)}")
        return False


def mp3_duration_is_estimated_from_probe(codec_info: Optional[Dict[str, Any]]) -> Optional[bool]:
    """Whether the probe that produced ``codec_info`` warned about MP3 duration.

    The raw probe's stderr carries ffprobe's "Estimating duration from
    bitrate" warning, the same signal :func:`mp3_duration_is_estimated` reads.
    Returns None when no probe log is available, so the caller checks the file.
    """
    probe_data = getattr(codec_info, 'probe_data', None)
    stderr = getattr(probe_data, 'stderr', None)
    if stderr is None:
        return None
    return 'Estimating duration from bitrate' in stderr


def file_probe_stat(filename: str):
    """The ``(size, mtime_ns)`` pair of a file, or None when it cannot be stated.

    A caller that hands probe facts to a later job records this pair with
    them, so the job can tell whether the file it opens is still the file
    that was probed.
    """
    try:
        st = os.stat(filename)
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns)


def probe_stat_matches(stat, filename: str, *, local_copy: bool = True) -> bool:
    """Whether a stat taken at probe time still describes ``filename``.

    ``local_copy`` is False when ``filename`` is a fresh copy of the stored
    object (a remote materialization): its mtime is the copy's, so only the
    size can match. A missing or malformed stat never matches, so callers
    fall back to probing the file themselves.
    """
    if not stat:
        return False
    try:
        size, mtime_ns = stat
        st = os.stat(filename)
    except (OSError, TypeError, ValueError):
        return False
    if st.st_size != size:
        return False
    return not local_copy or st.st_mtime_ns == mtime_ns


def _positive_or_absent(value) -> bool:
    """True when an ffprobe stream field is missing or a positive number."""
    if value is None:
        return True
    try:
        return int(value) > 0
    except (ValueError, TypeError):
        return False


def get_codec_info(filename: str, timeout: Optional[int] = None) -> CodecInfo:
    """
    Get codec information for a media file.

    Args:
        filename: Path to the media file
        timeout: Optional timeout in seconds

    Returns:
        Dictionary with keys:
        - audio_codec: Audio codec name (e.g., 'pcm_s16le', 'aac', 'mp3')
        - video_codec: Video codec name if present, or None
        - has_video: Boolean indicating if file contains video stream
        - has_audio: Boolean indicating if file contains audio stream
        - format_name: Container format name (e.g., 'wav', 'mov,mp4,m4a')
        - duration: Duration in seconds (float)
        - sample_rate: Audio sample rate if available
        - channels: Number of audio channels if available
        - bit_rate: Bit rate if available

    Raises:
        FFProbeError: if ffprobe fails to analyze the file
    """
    try:
        probe_data = probe(filename, timeout=timeout)
    except FFProbeError:
        raise

    result = {
        'audio_codec': None,
        'video_codec': None,
        'has_video': False,
        'has_audio': False,
        'format_name': None,
        'duration': None,
        'sample_rate': None,
        'channels': None,
        'bit_rate': None
    }

    # Extract format information
    if 'format' in probe_data:
        fmt = probe_data['format']
        result['format_name'] = fmt.get('format_name')
        
        if 'duration' in fmt:
            try:
                result['duration'] = float(fmt['duration'])
            except (ValueError, TypeError):
                pass
        
        if 'bit_rate' in fmt:
            try:
                result['bit_rate'] = int(fmt['bit_rate'])
            except (ValueError, TypeError):
                pass

    # Extract stream information
    if 'streams' in probe_data:
        for stream in probe_data['streams']:
            codec_type = stream.get('codec_type')
            codec_name = stream.get('codec_name')
            
            if codec_type == 'audio':
                # A file that is not audio can be misread as a stream with
                # no sample rate and no channels (#530); it cannot be decoded.
                if not _positive_or_absent(stream.get('sample_rate')) or not _positive_or_absent(stream.get('channels')):
                    continue
                result['has_audio'] = True
                if result['audio_codec'] is None:  # Use first audio stream
                    result['audio_codec'] = codec_name
                    result['sample_rate'] = stream.get('sample_rate')
                    result['channels'] = stream.get('channels')
            
            elif codec_type == 'video':
                # Cover art embedded in an audio file (MP3, M4A, FLAC) is a
                # one-frame video stream marked attached_pic; it is not video.
                if (stream.get('disposition') or {}).get('attached_pic'):
                    continue
                result['has_video'] = True
                if result['video_codec'] is None:  # Use first video stream
                    result['video_codec'] = codec_name

    return CodecInfo(result, probe_data=probe_data)


def try_repair_malformed_webm(filename: str, timeout: Optional[int] = None,
                              max_scan_bytes: int = 8 * 1024 * 1024) -> Optional[Dict[str, Any]]:
    """Repair a WebM/Matroska file whose EBML header is not at the front.

    A browser's MediaRecorder can assemble chunks such that the leading bytes of
    the uploaded .webm are not the EBML magic (``1A 45 DF A3``) — the real header
    appears further in. ffprobe/ffmpeg then reject the file ("EBML header parsing
    failed"). This is most often seen on crash-recovered recordings whose chunk
    order was scrambled in client storage (issue #340).

    When the file does not start with the EBML magic but contains it within the
    first ``max_scan_bytes``, this trims the leading bytes so the file starts at
    the real header. The trimmed candidate is written to a temp file and probed;
    the original is replaced ONLY if the trimmed file probes cleanly, so a false
    positive (the magic appearing by chance inside media data) never destroys the
    upload.

    Args:
        filename: Path to the file to repair in place.
        timeout: Optional probe timeout in seconds.
        max_scan_bytes: How far into the file to search for the header.

    Returns:
        The codec-info dict for the repaired file if the repair succeeded and the
        file now probes cleanly, otherwise None (file left untouched).
    """
    try:
        with open(filename, 'rb') as f:
            head = f.read(max_scan_bytes)
    except OSError as e:
        logger.warning(f"WebM repair: could not read {loggable_path(filename)}: {loggable_error(e, filename)}")
        return None

    if head[:4] == _EBML_MAGIC:
        return None  # already well-formed at the front — nothing to repair

    offset = head.find(_EBML_MAGIC)
    if offset <= 0:
        # Header not found ahead of the current start (or already at 0): either
        # this isn't a recoverable WebM or the header is missing entirely.
        return None

    tmp_path = f"{filename}.repair.tmp"
    try:
        with open(filename, 'rb') as src, open(tmp_path, 'wb') as dst:
            src.seek(offset)
            shutil.copyfileobj(src, dst, length=1024 * 1024)
    except OSError as e:
        logger.warning(f"WebM repair: could not write trimmed candidate for {loggable_path(filename)}: {loggable_error(e, filename)}")
        _quiet_remove(tmp_path)
        return None

    # Only commit the repair if the trimmed file actually probes as valid media.
    try:
        codec_info = get_codec_info(tmp_path, timeout=timeout)
    except FFProbeError as e:
        logger.warning(f"WebM repair: trimmed candidate for {loggable_path(filename)} still not probeable: {loggable_error(e, filename)}")
        _quiet_remove(tmp_path)
        return None

    try:
        os.replace(tmp_path, filename)
    except OSError as e:
        logger.warning(f"WebM repair: could not replace {loggable_path(filename)} with trimmed file: {loggable_error(e, filename)}")
        _quiet_remove(tmp_path)
        return None

    logger.info(f"WebM repair: trimmed {offset} leading bytes to reach EBML header in {loggable_path(filename)}")
    if isinstance(codec_info, CodecInfo):
        codec_info.repaired = True
    return codec_info


def _quiet_remove(path: str) -> None:
    """Best-effort removal of a temp file; never raises."""
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def is_video_file(filename: str, timeout: Optional[int] = None, codec_info: Optional[Dict[str, Any]] = None) -> bool:
    """
    Check if a file contains video streams.

    Args:
        filename: Path to the media file
        timeout: Optional timeout in seconds
        codec_info: Optional pre-fetched codec info to avoid redundant probe calls

    Returns:
        True if file contains video streams, False otherwise
    """
    try:
        if codec_info is None:
            codec_info = get_codec_info(filename, timeout=timeout)
        return codec_info['has_video']
    except FFProbeError as e:
        logger.warning(f"Failed to probe {loggable_path(filename)}: {loggable_error(e, filename)}")
        return False


def is_lossless_audio(filename: str, timeout: Optional[int] = None, codec_info: Optional[Dict[str, Any]] = None) -> bool:
    """
    Check if a file uses a lossless audio codec.

    Args:
        filename: Path to the media file
        timeout: Optional timeout in seconds
        codec_info: Optional pre-fetched codec info to avoid redundant probe calls

    Returns:
        True if file uses lossless audio codec, False otherwise
    """
    lossless_codecs = {
        'pcm_s16le', 'pcm_s24le', 'pcm_s32le',
        'pcm_f32le', 'pcm_f64le',
        'pcm_u8', 'pcm_u16le', 'pcm_u24le', 'pcm_u32le',
        'flac', 'alac', 'ape', 'wavpack', 'tta',
        'mlp', 'truehd'
    }
    
    try:
        if codec_info is None:
            codec_info = get_codec_info(filename, timeout=timeout)
        audio_codec = codec_info['audio_codec']
        return audio_codec in lossless_codecs if audio_codec else False
    except FFProbeError as e:
        logger.warning(f"Failed to probe {loggable_path(filename)}: {loggable_error(e, filename)}")
        return False


def get_duration(filename: str, timeout: Optional[int] = None, codec_info: Optional[Dict[str, Any]] = None) -> Optional[float]:
    """
    Get the duration of a media file in seconds.

    Uses multiple methods to determine duration:
    1. Format-level duration (fastest, works for most files)
    2. Packet timestamps fallback (for files without duration metadata like some WebM)

    Args:
        filename: Path to the media file
        timeout: Optional timeout in seconds
        codec_info: Optional pre-fetched codec info to avoid redundant probe calls

    Returns:
        Duration in seconds, or None if unable to determine
    """
    try:
        if codec_info is None:
            codec_info = get_codec_info(filename, timeout=timeout)

        # Try format-level duration first
        if codec_info['duration'] is not None:
            return codec_info['duration']

        # Fallback: scan packets to find the last timestamp
        # This works for WebM and other files without duration metadata
        return _get_duration_from_packets(filename, timeout=timeout)
    except FFProbeError as e:
        logger.warning(f"Failed to probe {loggable_path(filename)}: {loggable_error(e, filename)}")
        return None


def _get_duration_from_packets(filename: str, timeout: Optional[int] = None) -> Optional[float]:
    """
    Get duration by scanning packet timestamps (fallback for files without duration metadata).

    This is slower than format-level duration but works for WebM and similar files
    that don't store duration in the container metadata.

    Args:
        filename: Path to the media file
        timeout: Optional timeout in seconds

    Returns:
        Duration in seconds, or None if unable to determine
    """
    # Same always-bounded default as the format probe: a caller that passes
    # no explicit timeout still must not hang a worker forever.
    if timeout is None:
        try:
            timeout = max(10, int(os.getenv('FFPROBE_TIMEOUT_SECONDS', '60')))
        except (TypeError, ValueError):
            timeout = 60

    p = None
    try:
        args = [
            'ffprobe', '-v', 'error',
            '-show_entries', 'packet=pts_time',
            '-select_streams', 'a:0',  # First audio stream
            '-of', 'csv=p=0',
            *MEDIA_INPUT, filename
        ]

        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        # Stream the packet timestamps, retaining only the last valid one
        # instead of buffering the whole scan in memory.
        last_valid_time = None

        def _scan_packets():
            nonlocal last_valid_time
            for raw_line in p.stdout:
                line = decode_ffmpeg_output(raw_line).strip()
                if line and line != 'N/A':
                    try:
                        last_valid_time = float(line)
                    except ValueError:
                        continue

        reader = threading.Thread(target=_scan_packets, daemon=True)
        reader.start()
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            logger.warning(f"Packet scan timed out for {loggable_path(filename)}")
            p.kill()
            p.wait()
            reader.join(timeout=5)
            return None
        reader.join()

        if p.returncode != 0:
            logger.debug(f"Packet scan failed for {filename}")
            return None

        if last_valid_time is not None:
            logger.debug(f"Got duration from packets for {filename}: {last_valid_time}")
            return last_valid_time

        return None
    except Exception as e:
        if p is not None:
            try:
                if p.poll() is None:
                    p.kill()
                    p.wait()
            except Exception:
                pass
        logger.warning(f"Error scanning packets for {loggable_path(filename)}: {loggable_error(e, filename)}")
        return None


def get_creation_date(filename: str, timeout: Optional[int] = None, use_file_mtime: bool = True) -> Optional[datetime]:
    """
    Extract the creation/recording date from a media file's metadata.

    Checks various metadata tags commonly used by recorders and devices:
    - creation_time (MP4, M4A, MOV)
    - date (various formats)
    - encoded_date (some encoders)

    Falls back to file modification time if no metadata found and use_file_mtime is True.

    Args:
        filename: Path to the media file
        timeout: Optional timeout in seconds
        use_file_mtime: If True, fall back to file modification time when no metadata found

    Returns:
        datetime object if creation date found, None otherwise
    """

    try:
        probe_data = probe(filename, timeout=timeout)
    except FFProbeError as e:
        logger.warning(f"Failed to probe {loggable_path(filename)} for creation date: {loggable_error(e, filename)}")
        # Even if probe fails, we can still try file mtime
        if use_file_mtime:
            return _get_file_mtime(filename)
        return None

    return creation_date_from_probe(probe_data, filename=filename, use_file_mtime=use_file_mtime)


def creation_date_from_probe(probe_data: Dict[str, Any], filename: Optional[str] = None,
                             use_file_mtime: bool = True) -> Optional[datetime]:
    """Extract the recording date from a probe payload already in hand.

    The tag search and log lines are :func:`get_creation_date`'s; that helper
    calls this one for the payload of the file it probes. ``filename`` names
    the file in logs and supplies the modification time fallback.
    """
    # Tags to check for creation date (in order of preference)
    date_tags = ['creation_time', 'date', 'encoded_date', 'date_recorded', 'recording_time']

    # Check format-level tags first
    if 'format' in probe_data and 'tags' in probe_data['format']:
        tags = probe_data['format']['tags']
        for tag in date_tags:
            # Check both lowercase and original case
            value = tags.get(tag) or tags.get(tag.upper())
            if value:
                parsed = _parse_date_string(value)
                if parsed:
                    logger.debug(f"Found creation date from format tag '{tag}': {parsed}")
                    return parsed

    # Check stream-level tags
    if 'streams' in probe_data:
        for stream in probe_data['streams']:
            if 'tags' in stream:
                tags = stream['tags']
                for tag in date_tags:
                    value = tags.get(tag) or tags.get(tag.upper())
                    if value:
                        parsed = _parse_date_string(value)
                        if parsed:
                            logger.debug(f"Found creation date from stream tag '{tag}': {parsed}")
                            return parsed

    # Fall back to file modification time
    if use_file_mtime and filename is not None:
        mtime = _get_file_mtime(filename)
        if mtime:
            logger.debug(f"Using file modification time as creation date: {mtime}")
            return mtime

    if filename is not None:
        logger.debug(f"No creation date found for {filename}")
    return None


def _get_file_mtime(filename: str) -> Optional[datetime]:
    """
    Get the file's modification time as a datetime.

    Args:
        filename: Path to the file

    Returns:
        datetime object or None if unable to get mtime
    """
    import os

    try:
        stat_info = os.stat(filename)
        # Naive UTC, the storage convention (was server-local time, #412 B6).
        from datetime import timezone as _tz
        return datetime.fromtimestamp(stat_info.st_mtime, tz=_tz.utc).replace(tzinfo=None)
    except (OSError, ValueError) as e:
        logger.warning(f"Failed to get file mtime for {loggable_path(filename)}: {loggable_error(e, filename)}")
        return None


def _parse_date_string(date_str: str) -> Optional[datetime]:
    """
    Parse various date string formats commonly found in media metadata.

    Args:
        date_str: Date string to parse

    Returns:
        datetime object if parsing successful, None otherwise
    """
    if not date_str:
        return None

    # Common formats in media files
    formats = [
        '%Y-%m-%dT%H:%M:%S.%fZ',      # ISO 8601 with microseconds and Z
        '%Y-%m-%dT%H:%M:%SZ',          # ISO 8601 with Z
        '%Y-%m-%dT%H:%M:%S.%f%z',      # ISO 8601 with microseconds and timezone
        '%Y-%m-%dT%H:%M:%S%z',         # ISO 8601 with timezone
        '%Y-%m-%dT%H:%M:%S.%f',        # ISO 8601 with microseconds
        '%Y-%m-%dT%H:%M:%S',           # ISO 8601 basic
        '%Y-%m-%d %H:%M:%S',           # Common datetime
        '%Y/%m/%d %H:%M:%S',           # Alternate datetime
        '%Y-%m-%d',                     # Date only
        '%Y/%m/%d',                     # Alternate date only
        '%d-%m-%Y %H:%M:%S',           # European format
        '%d/%m/%Y %H:%M:%S',           # European format alternate
    ]

    # Clean up the string
    date_str = date_str.strip()

    for fmt in formats:
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue

    # Try fromisoformat as a fallback (handles many ISO variants)
    try:
        # Replace Z with +00:00 for fromisoformat compatibility
        clean_str = date_str.replace('Z', '+00:00')
        return datetime.fromisoformat(clean_str)
    except ValueError:
        pass

    logger.debug(f"Could not parse date string: {date_str}")
    return None