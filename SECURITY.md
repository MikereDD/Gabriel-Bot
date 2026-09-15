# Security Policy

## Reporting a vulnerability

Please avoid publishing exploitable security details, Telegram bot tokens, private configuration, owner/user IDs, or sensitive log contents in a public issue.

For a suspected vulnerability, provide the minimum information needed to reproduce the problem and redact secrets before sharing logs or configuration excerpts. If a private reporting channel is available on the repository, prefer it for vulnerabilities that could expose credentials or enable abuse.

## Credential handling

Gabriel's real `config/gabrielrc.py` is private runtime configuration and must not be committed. The standard deployed configuration lives outside the repository at `~/bots/config/gabrielrc.py`. Bot tokens should be rotated immediately through BotFather if they are ever exposed.

The checked-in `config/gabrielrc.example.py` must contain placeholders only. `GABRIEL_CONFIG` may point Gabriel at an external private configuration, and `GABRIEL_TOKEN` may provide the token through the environment.

## Supported versions

Security fixes target the current development line unless a release explicitly states otherwise.
