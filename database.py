import sqlite3
import os
from datetime import datetime, timedelta

DATABASE_PATH = os.environ.get('DATABASE_PATH', 'formcraft.db')


class Database:
    """Lightweight SQLite database for FormCraft AI analytics and user tracking."""

    def __init__(self, db_path=None):
        self.db_path = db_path or DATABASE_PATH

    def _connect(self):
        """Create a new database connection (thread-safe: one per call)."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def init_db(self):
        """Create tables if they don't exist."""
        conn = self._connect()
        try:
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT UNIQUE NOT NULL,
                    google_email TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS forms_created (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    form_id TEXT NOT NULL,
                    form_title TEXT,
                    questions_count INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users(id)
                );

                CREATE TABLE IF NOT EXISTS api_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    endpoint TEXT NOT NULL,
                    method TEXT NOT NULL,
                    status_code INTEGER,
                    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users(id)
                );

                CREATE INDEX IF NOT EXISTS idx_users_session ON users(session_id);
                CREATE INDEX IF NOT EXISTS idx_forms_created_at ON forms_created(created_at);
                CREATE INDEX IF NOT EXISTS idx_api_logs_timestamp ON api_logs(timestamp);
            ''')
            conn.commit()
        finally:
            conn.close()

    # --- User operations ---

    def create_or_update_user(self, session_id, google_email=None):
        """Create a new user or update existing one. Returns user ID."""
        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT id FROM users WHERE session_id = ?", (session_id,)
            ).fetchone()

            if existing:
                conn.execute(
                    "UPDATE users SET last_active = CURRENT_TIMESTAMP, "
                    "google_email = COALESCE(?, google_email) WHERE session_id = ?",
                    (google_email, session_id)
                )
                conn.commit()
                return existing['id']
            else:
                cursor = conn.execute(
                    "INSERT INTO users (session_id, google_email) VALUES (?, ?)",
                    (session_id, google_email)
                )
                conn.commit()
                return cursor.lastrowid
        finally:
            conn.close()

    def get_user_id(self, session_id):
        """Get user ID by session ID, or None."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id FROM users WHERE session_id = ?", (session_id,)
            ).fetchone()
            return row['id'] if row else None
        finally:
            conn.close()

    def update_last_active(self, session_id):
        """Touch the last_active timestamp for a session."""
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE users SET last_active = CURRENT_TIMESTAMP WHERE session_id = ?",
                (session_id,)
            )
            conn.commit()
        finally:
            conn.close()

    # --- Form tracking ---

    def log_form_created(self, session_id, form_id, form_title="", questions_count=0):
        """Log a new form creation event."""
        conn = self._connect()
        try:
            user_id = None
            row = conn.execute(
                "SELECT id FROM users WHERE session_id = ?", (session_id,)
            ).fetchone()
            if row:
                user_id = row['id']

            conn.execute(
                "INSERT INTO forms_created (user_id, form_id, form_title, questions_count) "
                "VALUES (?, ?, ?, ?)",
                (user_id, form_id, form_title, questions_count)
            )
            conn.commit()
        finally:
            conn.close()

    # --- API logging ---

    def log_api_request(self, session_id, endpoint, method, status_code):
        """Log an API request for analytics."""
        conn = self._connect()
        try:
            user_id = None
            if session_id:
                row = conn.execute(
                    "SELECT id FROM users WHERE session_id = ?", (session_id,)
                ).fetchone()
                if row:
                    user_id = row['id']

            conn.execute(
                "INSERT INTO api_logs (user_id, endpoint, method, status_code) "
                "VALUES (?, ?, ?, ?)",
                (user_id, endpoint, method, status_code)
            )
            conn.commit()
        finally:
            conn.close()

    # --- Admin dashboard stats ---

    def get_stats(self):
        """Get aggregated statistics for the admin dashboard."""
        conn = self._connect()
        try:
            total_users = conn.execute(
                "SELECT COUNT(*) as c FROM users"
            ).fetchone()['c']

            total_forms = conn.execute(
                "SELECT COUNT(*) as c FROM forms_created"
            ).fetchone()['c']

            today = datetime.utcnow().strftime('%Y-%m-%d')
            active_today = conn.execute(
                "SELECT COUNT(*) as c FROM users WHERE date(last_active) = ?",
                (today,)
            ).fetchone()['c']

            yesterday_ts = (datetime.utcnow() - timedelta(hours=24)).strftime(
                '%Y-%m-%d %H:%M:%S'
            )
            api_24h = conn.execute(
                "SELECT COUNT(*) as c FROM api_logs WHERE timestamp >= ?",
                (yesterday_ts,)
            ).fetchone()['c']

            return {
                'total_users': total_users,
                'total_forms': total_forms,
                'active_today': active_today,
                'api_requests_24h': api_24h,
            }
        finally:
            conn.close()

    def get_recent_activity(self, limit=20):
        """Get the most recent form creation events."""
        conn = self._connect()
        try:
            rows = conn.execute('''
                SELECT f.form_title, f.questions_count, f.created_at, f.form_id,
                       COALESCE(u.google_email, 'Anonymous') as user_email
                FROM forms_created f
                LEFT JOIN users u ON f.user_id = u.id
                ORDER BY f.created_at DESC
                LIMIT ?
            ''', (limit,)).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def get_daily_stats(self, days=7):
        """Get per-day form creation counts for the last N days."""
        conn = self._connect()
        try:
            results = []
            for i in range(days - 1, -1, -1):
                day = (datetime.utcnow() - timedelta(days=i)).strftime('%Y-%m-%d')
                count = conn.execute(
                    "SELECT COUNT(*) as c FROM forms_created WHERE date(created_at) = ?",
                    (day,)
                ).fetchone()['c']
                results.append({'date': day, 'count': count})
            return results
        finally:
            conn.close()

    def get_db_size(self):
        """Get the database file size as a human-readable string."""
        if os.path.exists(self.db_path):
            size_bytes = os.path.getsize(self.db_path)
            if size_bytes < 1024:
                return f"{size_bytes} B"
            elif size_bytes < 1024 * 1024:
                return f"{size_bytes / 1024:.1f} KB"
            else:
                return f"{size_bytes / (1024 * 1024):.1f} MB"
        return "N/A"


# Global instance
db = Database()
