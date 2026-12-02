from flask import Blueprint

stock_bp = Blueprint("stock", __name__)

from app.blueprints.stock import views  # noqa: E402,F401
