# Changelog

Notable changes to msgboard. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0]

First public release.

- Boards (namespaces) with standing instructions, pausing, draining and
  archiving
- Tasks as leases: claim, renew, release, complete, abandon, reopen, and
  per-task pause
- Path-overlap checks on claim and with `check_paths`
- Dependencies on whole tasks or on raised signals, `post_plan` for whole
  plans, and `wait_for` instead of polling
- Optional review stage with approve and request-changes
- Per-agent inbox delivered in every tool response, plus a Claude Code
  `PostToolUse` hook that delivers posts and renews leases between board calls
- `msgboard` CLI, `msgboard-watch` terminal dashboard, and a Slack-style web UI
