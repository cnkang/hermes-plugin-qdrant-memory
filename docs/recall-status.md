# Recall indicator

Hermes displays a recall indicator when the plugin returns memories for the
current turn. The indicator counts the complete private and shared records in
that foreground result, after applying the plugin's context limits. Background
searches do not change the indicator.

The indicator is cleared when a new turn or prefetch starts and when the session
ends or changes. Empty, denied, failed, and timed-out recalls show no indicator.
If Hermes stores oversized recall output separately and injects only a preview,
the indicator reports a generic recall without an exact count. The same generic
line is used when the host prefetch layout cannot be read. On Hermes main, the
indicator is shown with the first request and counts only facts that request
still injects after already-visible recall is left out.

With `plugins.isolation: host`, the plugin runs in a separate process and does not
receive the host's timeout or spill limit. In that mode, a late result can retain
an indicator, and a preview can report an exact count.

Historical Hermes hosts without `agent.memory_caller_scope`, such as the CI fixture
`4787e4d`, use the host's profile context to verify the caller. The indicator is
hidden from other profiles and from multiplexed callers that do not identify a
profile.

The indicator contains no memory text, queries, user identifiers, or credentials.
It uses the `RecallStatus` interface available in Hermes v1.0.1 and later.
