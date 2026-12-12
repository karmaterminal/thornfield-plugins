# Changelog

## 0.1.0 (2026-12-11)

- Added a stdio MCP bridge to NanoKVM-Go's `/api/mcp` for one or many boxes. It forwards screenshot,
  mouse and keyboard tools by default and the media tools only when a box's entry names them.
- Each connection is pinned to the box's certificate public key (SPKI SHA-256) before any HTTP byte is
  written. The API key is read at each request from a private regular file and must have the shape the
  box generates. Redirects are refused, and every HTTP request has a fixed deadline.
- Only an HTTP 404 to a session counts as a lost session: the request is sent once more on a new
  session. A JSON-RPC error is reported and never resent, and a reply that ends without its answer is an
  error. An answer that is not one well-formed JSON-RPC 2.0 response (no result and no error, both, an
  error without an integer code, a version other than 2.0, a result that is not an object, or two
  answers) is refused and never resent; the error for a call names the tool whose outcome is unknown.
  When its client closes, the bridge deletes the sessions it opened, including one whose initialize
  failed, each only with the key it was opened with.
- Accepts IPv6 literal URLs, caps `NANOKVM_TIMEOUT_MS` at the longest timer Node can run, and answers
  malformed input with JSON-RPC parse and method errors.
- Added the operating skill, the SSH pin procedure and tests against mock boxes that answer as
  NanoKVM-Go does.
