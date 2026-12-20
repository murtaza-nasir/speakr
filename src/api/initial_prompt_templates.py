"""
Initial-prompt template management.

CRUD for user-defined, reusable transcription initial-prompt texts. Mirrors the
transcript/export/naming template blueprints: user-scoped, JSON in/out, a single
is_default per user, and a create-defaults seeding endpoint. Plain text only —
these are ASR hints, not summarization prompts, and carry no variables.
"""

from flask import Blueprint, jsonify
from flask_login import login_required

from src.models import InitialPromptTemplate
from src.utils.localization import api_error, translate
from src.api.template_crud import (create_defaults_response, create_template, delete_template,
                                   list_templates_response, update_template)

# Create blueprint
initial_prompt_templates_bp = Blueprint('initial_prompt_templates', __name__)


@initial_prompt_templates_bp.route('/api/initial-prompt-templates', methods=['GET'])
@login_required
def get_initial_prompt_templates():
    """Get all initial-prompt templates for the current user."""
    return list_templates_response(InitialPromptTemplate)


def _prepare_initial_prompt_template(data):
    prompt = (data.get('template') or '') if data else ''
    hotwords = (data.get('hotwords') or '') if data else ''
    # A template needs a name and at least one of prompt / hotwords.
    if not data or not data.get('name') or not (prompt.strip() or hotwords.strip()):
        return None, (jsonify(api_error('name_and_prompt_required')), 400)
    return {
        'name': data['name'],
        'template': prompt,
        'hotwords': hotwords or None,
        'description': data.get('description'),
    }, None


@initial_prompt_templates_bp.route('/api/initial-prompt-templates', methods=['POST'])
@login_required
def create_initial_prompt_template():
    """Create a new transcription template (initial prompt and/or hotwords)."""
    return create_template(InitialPromptTemplate, _prepare_initial_prompt_template)


@initial_prompt_templates_bp.route('/api/initial-prompt-templates/<int:template_id>', methods=['PUT'])
@login_required
def update_initial_prompt_template(template_id):
    """Update an existing initial-prompt template."""
    return update_template(
        InitialPromptTemplate, template_id,
        nullable_fields=('hotwords',),
    )


@initial_prompt_templates_bp.route('/api/initial-prompt-templates/<int:template_id>', methods=['DELETE'])
@login_required
def delete_initial_prompt_template(template_id):
    """Delete an initial-prompt template."""
    return delete_template(InitialPromptTemplate, template_id)


def _default_initial_prompt_templates(user_id):
    starters = [
        ('Business meeting',
         'This is a business meeting.',
         '',
         'Generic business meeting context'),
        ('Interview',
         'This is an interview between an interviewer and an interviewee.',
         '',
         'One-on-one interview context'),
        ('Podcast',
         'This is a podcast episode with hosts and guests having a conversation.',
         '',
         'Podcast / multi-speaker conversation context'),
        ('Lecture',
         'This is an academic lecture given by a single speaker.',
         '',
         'Single-speaker lecture or presentation context'),
    ]
    return [
        InitialPromptTemplate(
            user_id=user_id,
            name=name,
            template=text,
            hotwords=hotwords or None,
            description=description,
            is_default=(idx == 0),
        )
        for idx, (name, text, hotwords, description) in enumerate(starters)
    ]


@initial_prompt_templates_bp.route('/api/initial-prompt-templates/create-defaults', methods=['POST'])
@login_required
def create_default_initial_prompt_templates():
    """Seed a few starter initial-prompt templates if the user has none."""
    return create_defaults_response(InitialPromptTemplate, _default_initial_prompt_templates,
                                          translate('server.apiMessage.userAlreadyHasTemplates'))
