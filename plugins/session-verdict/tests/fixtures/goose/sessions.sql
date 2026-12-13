-- Synthetic: schema from crates/goose/src/session/session_manager.rs (schema version 18), rows written by hand.
CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
INSERT INTO schema_version (version) VALUES (18);
CREATE TABLE sessions (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    user_set_name BOOLEAN DEFAULT FALSE,
    session_type TEXT NOT NULL DEFAULT 'user',
    working_dir TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    extension_data TEXT DEFAULT '{}',
    total_tokens INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read_tokens INTEGER,
    cache_write_tokens INTEGER,
    accumulated_total_tokens INTEGER,
    accumulated_input_tokens INTEGER,
    accumulated_output_tokens INTEGER,
    accumulated_cache_read_tokens INTEGER,
    accumulated_cache_write_tokens INTEGER,
    accumulated_cost REAL,
    schedule_id TEXT,
    recipe_json TEXT,
    user_recipe_values_json TEXT,
    provider_name TEXT,
    model_config_json TEXT,
    goose_mode TEXT NOT NULL DEFAULT 'auto',
    archived_at TIMESTAMP,
    project_id TEXT,
    parent_session_id TEXT,
    system_prompt_override TEXT,
    system_prompt_extras_json TEXT,
    container_id TEXT
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    role TEXT NOT NULL,
    content_json TEXT NOT NULL,
    created_timestamp INTEGER NOT NULL,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    tokens INTEGER,
    metadata_json TEXT
);
INSERT INTO sessions (id, name, working_dir) VALUES ('20261201_1', 'fixture', 'work');
INSERT INTO sessions (id, name, working_dir) VALUES ('20261201_2', 'other', 'elsewhere');
INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES ('msg_1', '20261201_1', 'user', '[{"type":"text","text":"Fix the failing test in calc.py, run the tests, and commit."}]', 1796119200, '{"userVisible":true,"agentVisible":true}');
INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES ('msg_2', '20261201_1', 'assistant', '[{"type":"text","text":"I will run the tests first."},{"type":"toolRequest","id":"tc1","toolCall":{"status":"success","value":{"name":"developer__shell","arguments":{"command":"python -m pytest -q"}}}},{"type":"toolRequest","id":"tc2","toolCall":{"status":"success","value":{"name":"developer__shell","arguments":{"command":"python check.py"}}}},{"type":"toolRequest","id":"tc3","toolCall":{"status":"success","value":{"name":"developer__shell","arguments":{"command":"ls"}}}}]', 1796119201, '{"userVisible":true,"agentVisible":true}');
INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES ('msg_3', '20261201_1', 'user', '[{"type":"toolResponse","id":"tc1","toolResult":{"status":"success","value":{"content":[{"type":"text","text":"F\n1 failed in 0.1s\n\nCommand exited with code 1"}],"structuredContent":{"stdout":"F\n1 failed in 0.1s\n\nCommand exited with code 1","stderr":"","exit_code":1},"isError":true}}},{"type":"toolResponse","id":"tc2","toolResult":{"status":"success","value":{"content":[{"type":"text","text":"\n\nCommand exited with code 3"}],"structuredContent":{"stdout":"\n\nCommand exited with code 3","stderr":"","exit_code":3},"isError":true}}},{"type":"toolResponse","id":"tc3","toolResult":{"status":"success","value":{"content":[{"type":"text","text":"calc.py\n"}],"isError":false}}}]', 1796119202, '{"userVisible":true,"agentVisible":true}');
INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES ('msg_4', '20261201_1', 'assistant', '[{"type":"toolRequest","id":"tc4","toolCall":{"status":"success","value":{"name":"developer__edit","arguments":{"path":"work/calc.py","before":"return a - b","after":"return a + b"}}}},{"type":"toolRequest","id":"tc5","toolCall":{"status":"success","value":{"name":"developer__write","arguments":{"path":"work/notes.md","content":"notes\n"}}}},{"type":"toolRequest","id":"tc6","toolCall":{"status":"success","value":{"name":"developer__shell","arguments":{"command":"python -m pytest -q"}}}}]', 1796119203, '{"userVisible":true,"agentVisible":true}');
INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES ('msg_5', '20261201_1', 'user', '[{"type":"toolResponse","id":"tc4","toolResult":{"status":"success","value":{"content":[{"type":"text","text":"Edited work/calc.py"}],"isError":false}}},{"type":"toolResponse","id":"tc5","toolResult":{"status":"success","value":{"content":[{"type":"text","text":"Wrote work/notes.md"}],"isError":false}}},{"type":"toolResponse","id":"tc6","toolResult":{"status":"success","value":{"content":[{"type":"text","text":".\n1 passed in 0.1s"}],"structuredContent":{"stdout":".\n1 passed in 0.1s","stderr":"","exit_code":0},"isError":false}}}]', 1796119204, '{"userVisible":true,"agentVisible":true}');
INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES ('msg_6', '20261201_1', 'assistant', '[{"type":"toolRequest","id":"tc7","toolCall":{"status":"success","value":{"name":"developer__shell","arguments":{"command":"git commit -am ''Fix add''"}}}},{"type":"toolRequest","id":"tc8","toolCall":{"status":"success","value":{"name":"developer__shell","arguments":{"command":"make build; make test"}}}},{"type":"toolRequest","id":"tc9","toolCall":{"status":"success","value":{"name":"developer__shell","arguments":{"command":"make build && make test"}}}},{"type":"toolRequest","id":"tc10","toolCall":{"status":"success","value":{"name":"developer__shell","arguments":{"command":"sleep 99"}}}},{"type":"toolRequest","id":"tc11","toolCall":{"status":"success","value":{"name":"developer__shell","arguments":{"command":"echo ''a;b''"}}}},{"type":"toolRequest","id":"tc12","toolCall":{"status":"success","value":{"name":"developer__shell","arguments":{"nocommand":1}}}},{"type":"toolRequest","id":"tc13","toolCall":{"status":"success","value":{"name":"developer__mystery","arguments":{"x":1}}}}]', 1796119205, '{"userVisible":true,"agentVisible":true}');
INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES ('msg_7', '20261201_1', 'user', '[{"type":"toolResponse","id":"tc7","toolResult":{"status":"success","value":{"content":[{"type":"text","text":"[main abc1234] Fix add"}],"structuredContent":{"stdout":"[main abc1234] Fix add","stderr":"","exit_code":0},"isError":false}}},{"type":"toolResponse","id":"tc8","toolResult":{"status":"success","value":{"content":[{"type":"text","text":"ok"}],"structuredContent":{"stdout":"ok","stderr":"","exit_code":0},"isError":false}}},{"type":"toolResponse","id":"tc9","toolResult":{"status":"success","value":{"content":[{"type":"text","text":"ok"}],"structuredContent":{"stdout":"ok","stderr":"","exit_code":0},"isError":false}}},{"type":"toolResponse","id":"tc10","toolResult":{"status":"success","value":{"content":[{"type":"text","text":"Command timed out after 1 seconds"}],"structuredContent":{"stdout":"","stderr":"","timed_out":true},"isError":true}}},{"type":"toolResponse","id":"tc11","toolResult":{"status":"success","value":{"content":[{"type":"text","text":"a;b"}],"structuredContent":{"stdout":"a;b","stderr":"","exit_code":0},"isError":false}}},{"type":"toolResponse","id":"tc12","toolResult":{"status":"error","error":"-32602: missing field command","error_data":{"code":-32602,"message":"missing field command"}}},{"type":"toolResponse","id":"tc13","toolResult":{"status":"success","value":{"content":[{"type":"text","text":"ok"}],"isError":false}}}]', 1796119206, '{"userVisible":true,"agentVisible":true}');
INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES ('msg_8', '20261201_1', 'assistant', '[{"type":"thinking","thinking":"plan","signature":"s"},{"type":"futureBlock","x":1},{"type":"text","text":"Done: the test now passes and the change is committed."}]', 1796119207, '{"userVisible":true,"agentVisible":true}');
INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES ('msg_9', '20261201_1', 'user', '[{"type":"text","text":"<context>turn</context>"}]', 1796119208, '{"userVisible":false,"agentVisible":true,"turnContext":true}');
INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES ('msg_bad', '20261201_1', 'assistant', 'not json', 1796119209, '{}');
INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES ('msg_other', '20261201_2', 'user', '[{"type":"text","text":"other session"}]', 1796119210, '{}');
