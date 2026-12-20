"""Shared CRUD and default handling for user-owned template blueprints."""

from datetime import datetime

from flask import jsonify
from flask_login import current_user

from src.database import db
from src.utils.localization import api_error, translate
from src.utils.request_body import bool_field, json_object_body


def list_templates_response(model):
    """The current user's templates of `model` as a JSON list."""
    templates = model.query.filter_by(user_id=current_user.id).all()
    return jsonify([template.to_dict() for template in templates])


def get_owned_template(model, template_id):
    """The current user's template with `template_id`, or None."""
    return model.query.filter_by(id=template_id, user_id=current_user.id).first()


def template_not_found_response():
    return jsonify(api_error('template_not_found')), 404


def _clear_defaults(model):
    model.query.filter_by(
        user_id=current_user.id,
        is_default=True,
    ).update({'is_default': False})


def prepare_named_template(data, extra_fields=()):
    """Validate the common name+template fields for a create request."""
    if not data or not data.get('name') or not data.get('template'):
        return None, (jsonify(api_error('name_and_template_required')), 400)
    fields = {
        'name': data['name'],
        'template': data['template'],
        'description': data.get('description'),
    }
    for field in extra_fields:
        fields[field] = data.get(field)
    return fields, None


def create_template(model, prepare):
    """Parse a create body, validate it and store a template row.

    `prepare(data)` returns (field values, error response). It runs before the
    ``is_default`` check so field validation keeps its order relative to it.
    """
    data, body_error = json_object_body()
    if body_error:
        return body_error
    fields, error = prepare(data)
    if error:
        return error

    # A JSON boolean only, checked before any default is cleared (#658)
    is_default, field_error = bool_field(data, 'is_default', False, 'invalid_is_default')
    if field_error:
        return field_error
    if is_default:
        _clear_defaults(model)

    template = model(user_id=current_user.id, is_default=is_default, **fields)
    db.session.add(template)
    db.session.commit()
    return jsonify(template.to_dict()), 201


def update_template(model, template_id, *, fields=('name', 'template', 'description'),
                    nullable_fields=(), prepare=None, apply=None):
    """Update an owned template, preserving optional-field and default rules."""
    template = get_owned_template(model, template_id)
    if not template:
        return template_not_found_response()

    data, body_error = json_object_body()
    if body_error:
        return body_error
    if not data:
        return jsonify(api_error('no_data_provided')), 400

    state = None
    if prepare is not None:
        state, error = prepare(data)
        if error:
            return error

    # A JSON boolean only, checked before any default is cleared (#658)
    is_default, field_error = bool_field(data, 'is_default', template.is_default, 'invalid_is_default')
    if field_error:
        return field_error
    if data.get('is_default') is True:
        _clear_defaults(model)

    for field in fields:
        setattr(template, field, data.get(field, getattr(template, field)))
    for field in nullable_fields:
        if field in data:
            setattr(template, field, data.get(field) or None)
    if apply is not None:
        apply(template, data, state)

    template.is_default = is_default
    template.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify(template.to_dict())


def delete_template(model, template_id, *, guard=None):
    """Delete an owned template; `guard(template)` can return an error response."""
    template = get_owned_template(model, template_id)
    if not template:
        return template_not_found_response()
    if guard is not None:
        error = guard(template)
        if error:
            return error
    db.session.delete(template)
    db.session.commit()
    return jsonify({'success': True})


def create_defaults_response(model, build_templates,
                             message_key='server.apiMessage.userAlreadyHasTemplates'):
    """Seed a user's starter templates when they have none."""
    if model.query.filter_by(user_id=current_user.id).count() > 0:
        return jsonify({'message': translate(message_key)}), 200
    templates = build_templates(current_user.id)
    for template in templates:
        db.session.add(template)
    db.session.commit()
    return jsonify({
        'success': True,
        'templates': [template.to_dict() for template in templates]
    }), 201
