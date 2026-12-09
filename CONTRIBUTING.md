# Contributing

Setup and the code rules are in [CLAUDE.md](CLAUDE.md). This file is about how changes land on `main`.

## Pull requests land as one squash commit

`main` only takes pull requests, merged with **Squash and merge**. The repository is set to use the PR title as the
commit subject and the PR description as the commit body, so whatever the PR says is what `git log` says forever.
Write the title and description as the commit message, and keep them current when the PR changes.

## Commit message format

```
fix(cards): settle a bill from card credits after it is restated

The billed amount stayed on a bill the card had already restated and
settled, and unbilled spend read lower than the card's own available
limit. Card-side credits now settle the bill first, as issuers apply
them, and a restated due only splits the outstanding, never lowers it.

Needs `python -m finboard rebuild` once merged.

Requested-by: Jane Doe <jane@example.com>
Co-authored-by: Claude Opus 5.5 <noreply@anthropic.com>
```

**Subject** ([Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/)):
`type(scope): summary`, at most 72 characters, ideally around 50.
- `type` is one of `feat`, `fix`, `perf`, `refactor`, `docs`, `test`, `build`, `ci`, `chore`, `revert`. Add `!` after
  the type or scope for a change that breaks an existing install or API (`feat(api)!: ...`).
- `scope` is optional and names the area: `cards`, `platforms`, `sms`, `gmail`, `store`, `api`, `ui`, `install`, ...
- The summary is in the imperative mood ("add", not "added" or "adds") and completes the sentence "If applied, this
  commit will ...". Lower case after the colon, no trailing period, no PR or issue number (GitHub appends the number).

**Body:** one blank line after the subject, then plain prose wrapped at 72 columns. Say what changed and why, from the
user's point of view, in 2 to 6 lines; a second short paragraph is fine for an upgrade step such as a rebuild. Leave out
how the code does it (the diff shows that): no table or column names, file lists, headings, bullet lists of internals,
checklists, test logs, status notes, emoji or "Generated with" lines. Longer detail, screenshots and test results go in
a PR comment, which does not end up in the commit.

**Trailers:** the last paragraph, after one blank line, in git's `Key: value` trailer form, one per line, nothing after
them:
- `Requested-by: Name <email>`: the person who asked for and drove the change, when they are not the author.
- `Co-authored-by: Name <email>`: everyone else who wrote it, AI assistants included. GitHub credits these.
- `Refs: #12`, `Fixes: #34` or `BREAKING CHANGE: what an existing install must do` when they apply.

Use a GitHub noreply address (`<id>+<login>@users.noreply.github.com`) for people, never a personal email.

## Tools

- `scripts/setup.sh` sets `.gitmessage` as the commit template and installs a `commit-msg` hook that checks the subject.
- `scripts/check-commit-msg.sh FILE` checks a commit message; `--pr` applies the stricter PR description rules. CI runs
  it on every pull request's title and description.
