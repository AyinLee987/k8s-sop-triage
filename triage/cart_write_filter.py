"""A retrieval hint for flat Online Boutique frontend logs, never a JSON validator."""

# Holmes' Python logs tool uses re.search(..., re.IGNORECASE). Anchor to prevent
# repeating the scans at every character. Allow arbitrary field order and retain
# failed requests. Always inspect the actual top-level fields on returned rows.
COMPLETIONS = (
    r'^(?-i:(?=.*"http\.req\.method"\s*:\s*"POST")'
    r'(?=.*"http\.req\.path"\s*:\s*"\\?/cart")'
    r'.*"message"\s*:\s*"request complete")'
)
