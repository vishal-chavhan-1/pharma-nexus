"""Pharma Nexus — pharmacy inventory and sales management.

Built with Python, Flask, PostgreSQL, HTML, CSS and JavaScript.
"""
import os
from datetime import timedelta

import click
from flask import Flask, g, render_template

from .auth import can, check_csrf, csrf_token, load_current_user
from .db import init_db


def create_app(config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-change-me"),
        DATABASE_URL=os.environ.get("DATABASE_URL"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    )
    if config:
        app.config.update(config)

    from . import api, views
    app.register_blueprint(views.bp)
    app.register_blueprint(api.bp)

    app.before_request(load_current_user)
    app.before_request(check_csrf)

    @app.context_processor
    def inject_globals():
        return {"current_user": g.get("user"), "can": can,
                "csrf_token": csrf_token}

    @app.errorhandler(403)
    def forbidden(_error):
        return render_template("error.html", code=403,
                               message="Your role does not allow this action."), 403

    @app.errorhandler(404)
    def not_found(_error):
        return render_template("error.html", code=404,
                               message="That page does not exist."), 404

    @app.cli.command("init-db")
    def init_db_command():
        """Create the database tables."""
        init_db()
        click.echo("Database tables are ready.")

    @app.cli.command("seed")
    def seed_command():
        """Load demo roles, users, medicines and stock."""
        from .seed import seed
        click.echo(seed())

    return app
