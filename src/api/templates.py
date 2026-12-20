"""
Transcript template management.

This blueprint was auto-generated from app.py route extraction.
"""

from flask import Blueprint
from flask_login import login_required

from src.models import TranscriptTemplate
from src.utils.localization import translate
from src.api.template_crud import (create_defaults_response, create_template, delete_template,
                                   list_templates_response, prepare_named_template, update_template)

# Create blueprint
templates_bp = Blueprint('templates', __name__)

# Global helpers (will be injected from app)
bcrypt = None
csrf = None
limiter = None

def init_templates_helpers(**kwargs):
    """Initialize helper functions and extensions from app."""
    global bcrypt, csrf, limiter
    bcrypt = kwargs.get('bcrypt')
    csrf = kwargs.get('csrf')
    limiter = kwargs.get('limiter')


# --- Routes ---

@templates_bp.route('/api/transcript-templates', methods=['GET'])
@login_required
def get_transcript_templates():
    """Get all transcript templates for the current user."""
    return list_templates_response(TranscriptTemplate)


def _prepare_transcript_template(data):
    return prepare_named_template(data, ('header',))


@templates_bp.route('/api/transcript-templates', methods=['POST'])
@login_required
def create_transcript_template():
    """Create a new transcript template."""
    return create_template(TranscriptTemplate, _prepare_transcript_template)


@templates_bp.route('/api/transcript-templates/<int:template_id>', methods=['PUT'])
@login_required
def update_transcript_template(template_id):
    """Update an existing transcript template."""
    return update_template(
        TranscriptTemplate, template_id,
        fields=('name', 'template', 'description', 'header'),
    )


@templates_bp.route('/api/transcript-templates/<int:template_id>', methods=['DELETE'])
@login_required
def delete_transcript_template(template_id):
    """Delete a transcript template."""
    return delete_template(TranscriptTemplate, template_id)


def _default_transcript_templates(user_id):
    return [
        # Default template 1: Simple conversation
        TranscriptTemplate(
            user_id=user_id,
            name="Simple Conversation",
            template="{{speaker}}: {{text}}",
            description="Clean format with just speaker names and text",
            is_default=True
        ),
        # Default template 2: Timestamped format
        TranscriptTemplate(
            user_id=user_id,
            name="Timestamped",
            template="[{{start_time}} - {{end_time}}] {{speaker}}: {{text}}",
            description="Format with timestamps and speaker names",
            is_default=False
        ),
        # Default template 3: Interview Q&A
        TranscriptTemplate(
            user_id=user_id,
            name="Interview Q&A",
            template="{{speaker|upper}}:\n{{text}}\n",
            description="Interview format with speaker names in uppercase",
            is_default=False
        ),
        # Default template 4: Meeting Minutes
        TranscriptTemplate(
            user_id=user_id,
            name="Meeting Minutes",
            template="• [{{start_time}}] {{speaker}}: {{text}}",
            description="Bulleted format ideal for meeting notes",
            is_default=False
        ),
        # Default template 5: Court Transcript
        TranscriptTemplate(
            user_id=user_id,
            name="Court Transcript",
            template="{{index}}    {{speaker|upper}}: {{text}}",
            description="Legal deposition format with line numbers",
            is_default=False
        ),
        # Default template 6: SRT Subtitle
        TranscriptTemplate(
            user_id=user_id,
            name="SRT Subtitle",
            template="{{index}}\n{{start_time|srt}} --> {{end_time|srt}}\n{{text}}\n",
            description="SRT subtitle format for video editing",
            is_default=False
        ),
        # Default template 7: Screenplay
        TranscriptTemplate(
            user_id=user_id,
            name="Screenplay",
            template="                    {{speaker|upper}}\n        {{text}}\n",
            description="Film script format with centered names",
            is_default=False
        ),
    ]


@templates_bp.route('/api/transcript-templates/create-defaults', methods=['POST'])
@login_required
def create_default_templates():
    """Create default templates for the user if they don't have any."""
    return create_defaults_response(TranscriptTemplate, _default_transcript_templates,
                                    translate('server.apiMessage.userAlreadyHasTemplates'))


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(__name__, 'ENABLE_INTERNAL_SHARING', 'ENABLE_AUTO_DELETION')
