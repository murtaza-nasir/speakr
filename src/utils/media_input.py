"""What ffmpeg and ffprobe may open when they read a stored or uploaded file.

Some input formats are lists of other files: HLS and DASH playlists, concat
scripts, SDP and others. ffmpeg opens every file such a list names, so an
uploaded playlist could name the stored audio of another user. Only formats
that hold their own media are accepted. ffmpeg applies both lists to files
opened from inside another file as well.

Every ffmpeg and ffprobe command places MEDIA_INPUT directly before its input
(tests/test_media_input_formats.py reads the commands in the source).
"""

# ffmpeg's names. A name that a build does not know is ignored, and a format
# that is not listed is refused. Do not add a format that reads other files:
# concat, dash, hls, image2, imf, rtp, rtsp, sap, sdp, webm_dash_manifest,
# avisynth, vapoursynth, vobsub.
SELF_CONTAINED_FORMATS = (
    # containers
    '3g2', '3gp', 'aiff', 'asf', 'asf_o', 'au', 'avi', 'caf', 'dhav', 'flv', 'gxf', 'iff', 'ivf', 'ivr', 'kux',
    'live_flv', 'm4a', 'matroska', 'mj2', 'mov', 'mp4', 'mpeg', 'mpegts', 'mxf', 'nsv', 'nut', 'ogg', 'rm', 'swf',
    'ty', 'w64', 'wav', 'webm', 'wtv', 'xwma',
    # audio
    'aa', 'aac', 'aax', 'ac3', 'ac4', 'act', 'adx', 'aea', 'amr', 'amrnb', 'amrwb', 'ape', 'aptx', 'aptx_hd', 'ast',
    'avr', 'bfstm', 'bit', 'brstm', 'codec2', 'codec2raw', 'daud', 'dfpwm', 'dsf', 'dss', 'dts', 'dtshd', 'eac3',
    'epaf', 'flac', 'g722', 'g723_1', 'g726', 'g726le', 'g728', 'g729', 'gsm', 'hcom', 'iamf', 'ilbc', 'ircam',
    'lc3', 'loas', 'mlp', 'mmf', 'mp3', 'mpc', 'mpc8', 'nistsphere', 'oma', 'osq', 'paf', 'pvf', 'qcp', 'qoa', 'rka',
    'sbc', 'sds', 'shn', 'sln', 'sox', 'spdif', 'tak', 'truehd', 'tta', 'voc', 'vqf', 'wsd', 'wv',
    # headerless audio
    'alaw', 'mulaw', 'f32be', 'f32le', 'f64be', 'f64le', 's8', 's16be', 's16le', 's24be', 's24le', 's32be', 's32le',
    'u8', 'u16be', 'u16le', 'u24be', 'u24le', 'u32be', 'u32le',
    # video streams without a container
    'av1', 'dirac', 'dv', 'h261', 'h263', 'h264', 'hevc', 'm4v', 'mjpeg', 'mpegvideo', 'obu', 'vc1', 'vvc',
)

_PROTOCOLS = ('-protocol_whitelist', 'file,pipe')

MEDIA_INPUT = (*_PROTOCOLS, '-format_whitelist', ','.join(SELF_CONTAINED_FORMATS))

# Only for a concat list that Speakr wrote itself (recording_stitch.py).
CONCAT_LIST_INPUT = (*_PROTOCOLS, '-format_whitelist', ','.join(('concat', *SELF_CONTAINED_FORMATS)))
