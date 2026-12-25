-- Message bodies remain in their original inbox or CRM tables.
CREATE TABLE linkedin_import_messages (
    import_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    PRIMARY KEY (import_id, thread_id, message_id)
);
