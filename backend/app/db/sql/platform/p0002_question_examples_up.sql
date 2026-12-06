-- Example questions for the question filter, with their embeddings (pgvector). Shared by all
-- companies: they describe kinds of questions, not anyone's data. Loaded by
-- `python -m app.cli load-question-examples` (also run by `migrate`).
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE question_examples (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    model       text NOT NULL,          -- embeddings from different models can't be compared
    kind        text NOT NULL CHECK (kind IN ('off_topic', 'injection', 'action', 'chat', 'allowed')),
    question    text NOT NULL CHECK (length(question) BETWEEN 1 AND 500),
    embedding   vector(384) NOT NULL,
    UNIQUE (model, question)
);

GRANT SELECT ON question_examples TO parttrail_platform;
