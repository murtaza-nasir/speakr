"""
Export template management API.

This blueprint provides CRUD operations for export templates,
following the same pattern as transcript templates.
"""

import os
from flask import Blueprint, jsonify, current_app
from flask_login import login_required, current_user

from src.models import ExportTemplate
from src.utils.localization import api_error, translate
from src.api.template_crud import (create_defaults_response, create_template, delete_template,
                                   list_templates_response, prepare_named_template, update_template)

# Create blueprint
export_templates_bp = Blueprint('export_templates', __name__)

# Configuration from environment
ENABLE_AUTO_EXPORT = os.environ.get('ENABLE_AUTO_EXPORT', 'false').lower() == 'true'


# --- Routes ---

@export_templates_bp.route('/api/export-templates', methods=['GET'])
@login_required
def get_export_templates():
    """Get all export templates for the current user."""
    return list_templates_response(ExportTemplate)


@export_templates_bp.route('/api/export-templates', methods=['POST'])
@login_required
def create_export_template():
    """Create a new export template."""
    return create_template(ExportTemplate, prepare_named_template)


@export_templates_bp.route('/api/export-templates/<int:template_id>', methods=['PUT'])
@login_required
def update_export_template(template_id):
    """Update an existing export template."""
    return update_template(ExportTemplate, template_id)


@export_templates_bp.route('/api/export-templates/<int:template_id>', methods=['DELETE'])
@login_required
def delete_export_template(template_id):
    """Delete an export template."""
    return delete_template(ExportTemplate, template_id)


def _default_export_templates(user_id):
    # Default template with localized labels
    return [ExportTemplate(
        user_id=user_id,
        name="Standard Export",
        template="""# {{title}}

## {{label.metadata}}

{{#if meeting_date}}- **{{label.date}}:** {{meeting_date}}
{{/if}}{{#if created_at}}- **{{label.created}}:** {{created_at}}
{{/if}}{{#if original_filename}}- **{{label.originalFile}}:** {{original_filename}}
{{/if}}{{#if file_size}}- **{{label.fileSize}}:** {{file_size}}
{{/if}}{{#if participants}}- **{{label.participants}}:** {{participants}}
{{/if}}{{#if tags}}- **{{label.tags}}:** {{tags}}
{{/if}}

{{#if notes}}## {{label.notes}}

{{notes}}

{{/if}}{{#if summary}}## {{label.summary}}

{{summary}}

{{/if}}{{#if transcription}}## {{label.transcription}}

{{transcription}}

{{/if}}""",
        description="Default export template with localized labels",
        is_default=True
    )]


@export_templates_bp.route('/api/export-templates/create-defaults', methods=['POST'])
@login_required
def create_default_export_templates():
    """Create default export template for the user if they don't have any."""
    return create_defaults_response(ExportTemplate, _default_export_templates,
                                    translate('server.apiMessage.userAlreadyHasTemplates'))


@export_templates_bp.route('/api/export/apply-filename-template', methods=['POST'])
@login_required
def apply_filename_template():
    """Rename the current user's existing export files to match their current
    filename template (#348).

    Re-renders every exported recording's filename, renames the files on disk
    (including "[deleted]_"-prefixed files, which keep their prefix) and
    updates the stored export_filename values. Missing files are skipped.
    """
    from src.file_exporter import ENABLE_AUTO_EXPORT as auto_export_enabled
    from src.file_exporter import apply_filename_template_for_user

    if not auto_export_enabled:
        return jsonify(api_error('auto_export_disabled')), 400

    try:
        result = apply_filename_template_for_user(current_user.id)
        return jsonify(result)
    except Exception as e:
        current_app.logger.error(f"Error applying export filename template: {e}")
        return jsonify(api_error('export_rename_failed')), 500
