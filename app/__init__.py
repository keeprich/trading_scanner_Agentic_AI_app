from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
import os
from sqlalchemy import text

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

db = SQLAlchemy()
login_manager = LoginManager()


def _ensure_user_columns(app: Flask) -> None:
    """Lightweight schema guard for SQLite deployments without Alembic."""
    with app.app_context():
        conn = db.engine.connect()
        try:
            rows = conn.execute(text("PRAGMA table_info(user)")).fetchall()
            existing = {row[1] for row in rows}

            required = {
                "oanda_api_token_enc": "TEXT",
                "oanda_account_id_enc": "TEXT",
                "oanda_env": "VARCHAR(20)",
                "oanda_credentials_saved_at": "DATETIME",
            }

            for col, col_type in required.items():
                if col not in existing:
                    conn.execute(text(f"ALTER TABLE user ADD COLUMN {col} {col_type}"))
            conn.commit()
        finally:
            conn.close()

def create_app():
    if load_dotenv:
        load_dotenv()

    app = Flask(__name__)
    
    # Configuration
    app.config['SECRET_KEY'] = 'your-secret-key-change-in-production'
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///trading_scanner.db'
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    
    # Initialize extensions
    db.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'
    
    # Import models before creating tables
    from app.models import User
    
    # Register blueprints
    from app.routes import main_bp, auth_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    
    # Create database tables
    with app.app_context():
        db.create_all()
    _ensure_user_columns(app)
    
    return app
