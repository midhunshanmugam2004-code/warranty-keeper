from pymongo import ASCENDING, MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from app.config import get_settings

_client: MongoClient | None = None


def get_client() -> MongoClient:
    global _client
    if _client is None:
        settings = get_settings()
        _client = MongoClient(
            settings.mongo_uri,
            serverSelectionTimeoutMS=3000,
            tz_aware=True,
        )
    return _client


def get_db() -> Database:
    settings = get_settings()
    return get_client()[settings.mongo_db_name]


def ensure_indexes(db: Database | None = None) -> None:
    target = db if db is not None else get_db()
    # Sparse unique indexes allow users who sign up with email-only OR mobile-only.
    try:
        existing = target.users.index_information()
        if "uniq_user_email" in existing and not existing["uniq_user_email"].get("sparse"):
            target.users.drop_index("uniq_user_email")
    except Exception:
        pass
    target.users.create_index(
        [("email", ASCENDING)],
        unique=True,
        sparse=True,
        name="uniq_user_email",
    )
    target.users.create_index(
        [("phone_digits", ASCENDING)],
        unique=True,
        sparse=True,
        name="uniq_user_phone",
    )
    target.users.create_index(
        [("phone_local_10", ASCENDING)],
        sparse=True,
        name="idx_user_phone_local_10",
    )
    target.rate_limits.create_index(
        [("expires_at", ASCENDING)],
        expireAfterSeconds=0,
        name="ttl_rate_limits_expiry",
    )
    target.items.create_index(
        [("user_id", ASCENDING), ("expiry_date", ASCENDING)],
        name="idx_items_user_expiry",
    )
    target.items.create_index(
        [("reminder_sent", ASCENDING), ("expiry_date", ASCENDING)],
        name="idx_items_reminder_due",
    )


def ping_db() -> bool:
    try:
        get_client().admin.command("ping")
        return True
    except PyMongoError:
        return False


def close_db() -> None:
    global _client
    if _client is not None:
        _client.close()
        _client = None
