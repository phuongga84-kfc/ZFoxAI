class ChatHistory:
    def __init__(self, database, max_turns):
        self.database = database
        self.max_turns = max_turns
        self.database.execute("PRAGMA secure_delete = ON")
        self.database.execute("""
            CREATE TABLE IF NOT EXISTS chat_turns (
                id INTEGER PRIMARY KEY,
                chat_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                prompt TEXT NOT NULL,
                answer TEXT NOT NULL
            )
        """)
        self.database.execute("""
            CREATE INDEX IF NOT EXISTS chat_turns_conversation
            ON chat_turns (chat_id, user_id, id)
        """)

    def get(self, chat_id, user_id):
        rows = self.database.execute(
            """SELECT prompt, answer FROM chat_turns
               WHERE chat_id = ? AND user_id = ?
               ORDER BY id DESC LIMIT ?""",
            (chat_id, user_id, self.max_turns),
        ).fetchall()
        return rows[::-1]

    def add(self, chat_id, user_id, prompt, answer):
        with self.database:
            self.database.execute(
                "INSERT INTO chat_turns (chat_id, user_id, prompt, answer) VALUES (?, ?, ?, ?)",
                (chat_id, user_id, prompt, answer),
            )
            self.database.execute(
                """DELETE FROM chat_turns WHERE id IN (
                       SELECT id FROM chat_turns WHERE chat_id = ? AND user_id = ?
                       ORDER BY id DESC LIMIT -1 OFFSET ?
                   )""",
                (chat_id, user_id, self.max_turns),
            )

    def clear(self, chat_id, user_id):
        with self.database:
            self.database.execute(
                "DELETE FROM chat_turns WHERE chat_id = ? AND user_id = ?",
                (chat_id, user_id),
            )
