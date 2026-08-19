# Security Policy

## Reporting a vulnerability

Please avoid publishing exploitable security details, Telegram bot tokens, private configuration, owner/user IDs, or sensitive log contents in a public issue.

For a suspected vulnerability, provide the minimum information needed to reproduce the problem and redact secrets before sharing logs or configuration excerpts. If a private reporting channel is available on the repository, prefer it for vulnerabilities that could expose credentials or enable abuse.

## Credential handling

Gabriel's real `config/cardbotrc.py` is private runtime configuration and must not be committed. Bot tokens should be rotated immediately through BotFather if they are ever exposed.

The checked-in `config/cardbotrc.example.py` must contain placeholders only.

## Supported versions

Security fixes target the current development line unless a release explicitly states otherwise.
