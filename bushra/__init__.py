import logging
import os
from logging.handlers import RotatingFileHandler

from flask import Flask, has_request_context

from .config import DevelopmentConfig
from .modals import db, migrate
from .modals.branches_db import Branch, BranchClasses
from .modules import admin_bp, auth_bp, main_bp
from .modals.staff_db import Teacher 

from flask_login import LoginManager, current_user
login_manager = LoginManager()
login_manager.login_view = 'auth.login'
login_manager.login_message_category = "warning"


@login_manager.user_loader
def load_user(user_id):
    """Reload a teacher, or a parent account stored as p:<id>."""
    text = str(user_id or "")
    if text.startswith("p:"):
        from .modals.parents_db import Parent

        try:
            return Parent.query.get(int(text[2:]))
        except ValueError:
            return None
    try:
        return Teacher.query.get(int(text))
    except (TypeError, ValueError):
        return None



# create app instant
def create_app(config_object=None):
    app = Flask(__name__, template_folder="templates")

    app.config.from_object(config_object or DevelopmentConfig)
    app.config["TEMPLATES_AUTO_RELOAD"] = True

    # register all blueprints
    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(main_bp)

    db.init_app(app)
    migrate.init_app(app, db)

    @app.context_processor
    def inject_branch_scope():
        from .modules.admin.utils.branch_utils import (
            locked_branch_id,
            user_can_select_branch,
        )

        if not has_request_context():
            return {"can_select_branch": False, "locked_branch_id": None}

        return {
            "can_select_branch": user_can_select_branch(),
            "locked_branch_id": locked_branch_id(),
        }

    @app.context_processor
    def inject_unread_messages():
        from .modules.admin.services.staff_messages import unread_count

        if not has_request_context() or not getattr(
            current_user, "is_authenticated", False
        ):
            return {"unread_message_count": 0}
        return {"unread_message_count": unread_count(current_user)}

    @app.context_processor
    def inject_parent_notice_unread():
        from .modules.admin.services.parent_notices import unread_count as parent_unread

        if not has_request_context() or not getattr(
            current_user, "is_authenticated", False
        ):
            return {"parent_notice_unread": 0}
        if not getattr(current_user, "is_parent", False):
            return {"parent_notice_unread": 0}
        return {"parent_notice_unread": parent_unread(current_user)}

    @app.context_processor
    def inject_branch_data():
        from .modules.admin.utils.branch_utils import user_can_select_branch

        if not has_request_context() or not getattr(
            current_user, "is_authenticated", False
        ):
            return {}

        if (
            user_can_select_branch()
            or getattr(current_user, "is_parent", False)
            or not getattr(current_user, "branch_id", None)
        ):
            return {"target_branch_info": None}

        branch = Branch.query.get(current_user.branch_id)

        return {
            "target_branch_info": branch,
        }

    if not os.path.exists("logs"):
        os.mkdir("logs")

    # Rotating file handler: 10MB per file, keep last 5 files
    file_handler = RotatingFileHandler(
        "logs/error.log", maxBytes=10 * 1024 * 1024, backupCount=5
    )
    file_handler.setLevel(logging.ERROR)

    # Logging format
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]"
    )
    file_handler.setFormatter(formatter)

    # Add handler to Flask app logger
    app.logger.addHandler(file_handler)

    # Optional: log to console during development
    if app.config.get("DEBUG"):
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.DEBUG)
        console_handler.setFormatter(formatter)
        app.logger.addHandler(console_handler)

    app.logger.setLevel(logging.INFO)
    app.logger.info("App startup")

    login_manager.init_app(app)

    def nav_unread_count():
        from flask_login import current_user

        from .modules.admin.services.staff_messages import unread_count

        if not has_request_context() or not getattr(
            current_user, "is_authenticated", False
        ):
            return 0
        if getattr(current_user, "is_parent", False):
            return 0
        return unread_count(current_user)

    app.add_template_global(nav_unread_count)

    from .modules.admin.utils.clock import nairobi_time

    app.add_template_filter(nairobi_time, name="nairobi")

    try:
        from .modules.admin.services.project_evidence import ensure_project_photo_root

        ensure_project_photo_root(app)
    except OSError:
        app.logger.exception("Project photo folder was not created")

    return app
