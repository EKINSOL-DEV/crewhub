-- CL-468: The `assistant` key in `meta` stores the agent ID for the automation builder chat.
-- Preserve an existing installation's partner agent if that agent exists and the key is unset.
-- Leave any existing assistant setting unchanged. Without a configured assistant, the chat
-- uses the Inbox lead until the owner chooses an assistant.
INSERT INTO meta (key, value, updated_at)
SELECT 'assistant', 'g-man', strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
 WHERE EXISTS (SELECT 1 FROM agents WHERE principal_id = 'g-man')
   AND NOT EXISTS (SELECT 1 FROM meta WHERE key = 'assistant');
