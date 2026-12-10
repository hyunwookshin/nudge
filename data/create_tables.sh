#!/bin/bash

set -e

HOST="nudge.cmqx6tpknayx.us-east-2.rds.amazonaws.com"
DB="nudge"

if [ -z "$NUDGE_MYSQL_USER" ] || [ -z "$NUDGE_MYSQL_PASSWORD" ]; then
    echo "Error: NUDGE_MYSQL_USER and NUDGE_MYSQL_PASSWORD must be set"
    exit 1
fi

mysql -h "$HOST" -u "$NUDGE_MYSQL_USER" -p"$NUDGE_MYSQL_PASSWORD" "$DB" <<'EOF'
CREATE TABLE IF NOT EXISTS reminders (
    id           VARCHAR(32)  NOT NULL,
    username     VARCHAR(255) NOT NULL,
    title        TEXT         NOT NULL,
    description  TEXT         NOT NULL,
    link         TEXT         NOT NULL DEFAULT '',
    time         DATETIME     NOT NULL,
    read_time    DATETIME     NOT NULL,
    priority     TINYINT      NOT NULL DEFAULT 2,
    closed       BOOLEAN      NOT NULL DEFAULT FALSE,
    snooze       INT          NOT NULL DEFAULT 0,
    repeat_days  INT          NOT NULL DEFAULT 0,
    kind         VARCHAR(16)  NOT NULL DEFAULT 'event',
    end_date     DATE         NULL,
    project_type VARCHAR(32)  NOT NULL DEFAULT '',
    image        VARCHAR(64)  NOT NULL DEFAULT '',   -- a project's picture (models/project_images.py)
    parent_id    VARCHAR(32)  NOT NULL DEFAULT '',

    PRIMARY KEY (id, username),
    INDEX idx_username (username),
    INDEX idx_time     (time)
);

CREATE TABLE IF NOT EXISTS templates (
    id           VARCHAR(32)  NOT NULL,
    username     VARCHAR(255) NOT NULL,
    title        TEXT         NOT NULL,
    description  TEXT         NOT NULL,
    link         TEXT         NOT NULL DEFAULT '',
    priority     TINYINT      NOT NULL DEFAULT 2,

    PRIMARY KEY (id, username),
    INDEX idx_username (username)
);

-- project-scoped tokens for chat agents (only the token's sha256 is stored)
CREATE TABLE IF NOT EXISTS project_tokens (
    token_sha256 CHAR(64)     NOT NULL,
    username     VARCHAR(255) NOT NULL,
    project_id   VARCHAR(32)  NOT NULL,
    created_at   DATETIME     NOT NULL,
    expires_at   DATETIME     NOT NULL,
    revoked_at   DATETIME     NULL,
    last_used_at DATETIME     NULL,
    scope        VARCHAR(16)  NOT NULL DEFAULT 'project',   -- 'project', or 'upcoming' (dashboard)

    PRIMARY KEY (token_sha256),
    INDEX idx_project (username, project_id)
);

-- what agents changed, so the user can see and undo it (summary/before_json are encrypted)
CREATE TABLE IF NOT EXISTS project_changes (
    id           CHAR(32)     NOT NULL,
    username     VARCHAR(255) NOT NULL,
    project_id   VARCHAR(32)  NOT NULL,
    token_sha256 CHAR(64)     NOT NULL,
    event_id     VARCHAR(40)  NOT NULL,
    action       VARCHAR(16)  NOT NULL,
    summary      TEXT         NOT NULL,
    before_json  MEDIUMTEXT   NULL,
    created_at   DATETIME(6)  NOT NULL,
    undone_at    DATETIME     NULL,

    PRIMARY KEY (id),
    INDEX idx_project (username, project_id)
);
EOF

echo "Done."
