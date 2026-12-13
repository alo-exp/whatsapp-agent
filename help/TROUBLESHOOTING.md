# Troubleshooting and common questions

**Why did the check stop?** Read the short `blocked` reason. If the computer slept, lost connectivity or just reconnected, allow the existing receiver to finish catching up. If it remains blocked, tell the operator the time and sanitized reason. Don't start a parallel receiver or clear a pause/halt file.

**Why isn't a particular chat or message in the batch?** Ask whether the chat is in the approved review scope. Older messages may fall outside the first sample; an already stored message edit or deletion doesn't create a new review item. A successful check doesn't prove all history is present. Don't widen the scope to investigate without approval.

**Why is the same packet showing up again?** It is awaiting acknowledgment. The operator should compare the batch ID with the last review and avoid repeated alerts. Do not erase the checkpoint.

**Why is local disk usage increasing?** The linked device downloads incoming media and keeps local account data; review packets also remain after acknowledgment. Ask the operator about free space and a safe retention plan. The optional app-level cap is a safety stop, not a disk quota or a cleanup feature. Deleting the store, media, session or state is not a recovery step.

**Why didn't the YouTube thumbnail appear?** Normal monitoring never prepares or sends thumbnails. The optional preview tool can test payload generation locally without sending; preparation and server acceptance do not guarantee client rendering. See the [preview guide](../tools/preview-payload/README.md). Don't repost an uncertain send without checking the original result.

**What should I send when reporting a problem?** Give the time, platform, dependency version if known, what you expected, and the sanitized status or reason. Do not post WhatsApp content, real chat IDs, configuration, files or raw logs in a GitHub issue.
