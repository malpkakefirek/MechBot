"""Schema for MechBot's SQLite database.

Every former key of the old ``mechy`` JSON blob now lives in its own table
with properly typed columns.
"""

TABLE_DEFINITIONS = (
    """
    CREATE TABLE IF NOT EXISTS permitted (
        user_id INTEGER PRIMARY KEY
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS lvl_roles (
        level INTEGER PRIMARY KEY,
        role_id INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS invites (
        member_id INTEGER PRIMARY KEY,
        invite_code TEXT NOT NULL,
        inviter_name TEXT NOT NULL,
        inviter_id INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS money (
        user_id INTEGER PRIMARY KEY,
        amount INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS xp (
        user_id INTEGER PRIMARY KEY,
        amount REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS temp_xp (
        user_id INTEGER PRIMARY KEY,
        amount REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS shop (
        name TEXT PRIMARY KEY,
        price INTEGER NOT NULL,
        role_id INTEGER,
        description TEXT NOT NULL,
        returnable INTEGER NOT NULL CHECK (returnable IN (0, 1))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS xp_blacklist (
        channel_id INTEGER PRIMARY KEY
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS xp_channel_settings (
        channel_id INTEGER PRIMARY KEY,
        multiplier REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS xp_category_settings (
        category_id INTEGER PRIMARY KEY,
        multiplier REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS locales (
        user_id INTEGER PRIMARY KEY,
        locale TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS alert_channel (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        channel_id INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS quote_channels (
        guild_id INTEGER PRIMARY KEY,
        channel_id INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS quotes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        quoted_user_id INTEGER,
        quoted_name TEXT NOT NULL,
        quoted_username TEXT,
        avatar_url TEXT,
        text TEXT NOT NULL,
        creator_id INTEGER NOT NULL,
        comment TEXT,
        message_link TEXT,
        style TEXT NOT NULL DEFAULT 'left',
        color TEXT NOT NULL DEFAULT 'gold',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS snowball_players (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        normal_balls INTEGER NOT NULL DEFAULT 0,
        yellow_balls INTEGER NOT NULL DEFAULT 0,
        ice_balls INTEGER NOT NULL DEFAULT 0,
        points INTEGER NOT NULL DEFAULT 0,
        gathered_total INTEGER NOT NULL DEFAULT 0,
        thrown_total INTEGER NOT NULL DEFAULT 0,
        attacks_count INTEGER NOT NULL DEFAULT 0,
        wins INTEGER NOT NULL DEFAULT 0,
        losses INTEGER NOT NULL DEFAULT 0,
        has_shovel INTEGER NOT NULL DEFAULT 0 CHECK (has_shovel IN (0, 1)),
        wall_inventory INTEGER NOT NULL DEFAULT 0,
        wall_durability INTEGER NOT NULL DEFAULT 0,
        last_gather_at TEXT,
        freeze_until TEXT,
        shield_until TEXT,
        PRIMARY KEY (guild_id, user_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS snowball_targets (
        guild_id INTEGER NOT NULL,
        attacker_id INTEGER NOT NULL,
        target_id INTEGER NOT NULL,
        PRIMARY KEY (guild_id, attacker_id, target_id)
    )
    """,
)

QUOTE_INDEX = "CREATE INDEX IF NOT EXISTS idx_quotes_guild_id ON quotes(guild_id)"

QUOTE_MIGRATIONS = (
    ("style", "ALTER TABLE quotes ADD COLUMN style TEXT NOT NULL DEFAULT 'left'"),
    ("color", "ALTER TABLE quotes ADD COLUMN color TEXT NOT NULL DEFAULT 'gold'"),
)

SNOWBALL_MIGRATIONS = (
    ("shield_until", "ALTER TABLE snowball_players ADD COLUMN shield_until TEXT"),
)


def _migrate_quote_style_columns(cursor):
    """Add quote style/color columns to databases created by older versions."""
    columns = {row[1] for row in cursor.execute("PRAGMA table_info(quotes)")}
    for column, statement in QUOTE_MIGRATIONS:
        if column not in columns:
            cursor.execute(statement)


def _migrate_snowball_columns(cursor):
    """Add newer snowball columns to databases created by older versions."""
    columns = {row[1] for row in cursor.execute("PRAGMA table_info(snowball_players)")}
    for column, statement in SNOWBALL_MIGRATIONS:
        if column not in columns:
            cursor.execute(statement)


def create_tables(conn):
    """Create every table if it doesn't exist yet."""
    cursor = conn.cursor()
    for definition in TABLE_DEFINITIONS:
        cursor.execute(definition)
    cursor.execute(QUOTE_INDEX)
    _migrate_quote_style_columns(cursor)
    _migrate_snowball_columns(cursor)
    conn.commit()
    cursor.close()


def initialize_database(conn):
    """Prepare the database for the bot and print a short row-count summary."""
    create_tables(conn)

    cursor = conn.cursor()
    print("\n==============================")
    print("DATABASE READY:")
    for definition in TABLE_DEFINITIONS:
        # The first identifier after CREATE TABLE IF NOT EXISTS is the name.
        table = definition.split("IF NOT EXISTS", 1)[1].strip().split(None, 1)[0]
        cursor.execute(f"SELECT COUNT(*) FROM {table}")
        print(f"{table} — {cursor.fetchone()[0]} rows")
    cursor.close()
    print("==============================\n")
