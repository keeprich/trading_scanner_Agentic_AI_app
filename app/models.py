from app import db, login_manager
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime
import base64
import hashlib
import os

from cryptography.fernet import Fernet


def _build_fernet() -> Fernet:
    key = os.getenv("CREDENTIAL_ENCRYPTION_KEY", "").strip()
    if key:
        return Fernet(key.encode("utf-8"))

    # Fallback derivation from SECRET_KEY for local/dev convenience.
    # For production, set CREDENTIAL_ENCRYPTION_KEY explicitly.
    secret = os.getenv("SECRET_KEY", "change-this-in-production")
    derived = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(derived))

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    is_admin = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    oanda_api_token_enc = db.Column(db.Text, nullable=True)
    oanda_account_id_enc = db.Column(db.Text, nullable=True)
    oanda_env = db.Column(db.String(20), nullable=True)
    oanda_credentials_saved_at = db.Column(db.DateTime, nullable=True)
    
    def set_password(self, password):
        self.password_hash = generate_password_hash(password)
    
    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def set_oanda_credentials(self, api_token: str, account_id: str, env: str) -> None:
        fernet = _build_fernet()
        self.oanda_api_token_enc = fernet.encrypt(api_token.strip().encode("utf-8")).decode("utf-8")
        self.oanda_account_id_enc = fernet.encrypt(account_id.strip().encode("utf-8")).decode("utf-8")
        self.oanda_env = (env or "practice").strip().lower()
        self.oanda_credentials_saved_at = datetime.utcnow()

    def clear_oanda_credentials(self) -> None:
        self.oanda_api_token_enc = None
        self.oanda_account_id_enc = None
        self.oanda_env = None
        self.oanda_credentials_saved_at = None

    def has_saved_oanda_credentials(self) -> bool:
        return bool(self.oanda_api_token_enc and self.oanda_account_id_enc and self.oanda_env)

    def get_oanda_credentials(self) -> tuple[str, str, str] | None:
        if not self.has_saved_oanda_credentials():
            return None
        fernet = _build_fernet()
        try:
            token = fernet.decrypt(self.oanda_api_token_enc.encode("utf-8")).decode("utf-8")
            account_id = fernet.decrypt(self.oanda_account_id_enc.encode("utf-8")).decode("utf-8")
            env = (self.oanda_env or "practice").strip().lower()
            return token, account_id, env
        except Exception:
            return None

    def masked_oanda_account_id(self) -> str | None:
        creds = self.get_oanda_credentials()
        if not creds:
            return None
        account_id = creds[1]
        if len(account_id) <= 4:
            return "*" * len(account_id)
        return ("*" * (len(account_id) - 4)) + account_id[-4:]

class BlogPost(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    category = db.Column(db.String(50), nullable=False)
    author = db.Column(db.String(120), nullable=False)
    content = db.Column(db.Text, nullable=False)
    excerpt = db.Column(db.String(500), nullable=False)
    read_time = db.Column(db.Integer, default=5)
    featured = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    def __repr__(self):
        return f'<BlogPost {self.title}>'

@login_manager.user_loader
def load_user(id):
    return User.query.get(int(id))
