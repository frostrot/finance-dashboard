#!/bin/sh
# Check a commit message against CONTRIBUTING.md.
#   scripts/check-commit-msg.sh FILE        commit-msg hook: the subject and line widths
#   scripts/check-commit-msg.sh --pr FILE   a PR title (line 1) and description (the rest), which squash and merge
#                                           turns into the commit; also rejects headings, lists, logs and footers
# Exit 1 with one line per problem.
set -eu
pr=0
[ "${1-}" = "--pr" ] && { pr=1; shift; }
[ $# -eq 1 ] || { echo "usage: $0 [--pr] FILE" >&2; exit 2; }

# commit-msg hook: strip Co-authored-by and generated-by lines from the commit itself, because GitHub copies a branch
# commit's co-author trailers into the squash commit on main (CONTRIBUTING.md)
if [ $pr = 0 ] && grep -qiE '^co-authored-by:|generated with \[?claude' "$1"; then
  # drop them, then squeeze the blank lines they leave and trim the end
  grep -viE '^co-authored-by:|generated with \[?claude' "$1" | cat -s | awk '{l[NR]=$0} END {n=NR; while (n>0 && l[n]=="") n--; for (i=1;i<=n;i++) print l[i]}' > "$1.tmp" || true
  mv "$1.tmp" "$1"
  echo "commit-msg: removed Co-authored-by / generated-by lines (CONTRIBUTING.md)" >&2
fi

# drop CRs (GitHub bodies), git comment lines and everything below a scissors line
msg=$(tr -d '\r' < "$1" | awk '/^# -+ >8 -+$/ {exit} !/^#/ || pr {print}' pr="$pr")
subject=$(printf '%s\n' "$msg" | sed -n 1p)

# git's own subjects and branch-only commits that squash and merge rewrites anyway
if [ $pr = 0 ]; then
  case "$subject" in Merge\ *|Revert\ \"*|fixup!\ *|squash!\ *|amend!\ *) exit 0 ;; esac
fi

printf '%s\n' "$msg" | awk -v pr="$pr" '
  function bad(s) { print "commit message: " s; n++ }
  { line[NR] = $0 }
  END {
    # trim trailing blank lines
    last = NR; while (last > 0 && line[last] ~ /^[ \t]*$/) last--
    s = line[1]
    if (s !~ /^(feat|fix|perf|refactor|docs|test|build|ci|chore|revert)(\([a-z0-9][a-z0-9_.\/-]*\))?!?: [^ ]/)
      bad("subject must be \"type(scope): summary\" (types: feat fix perf refactor docs test build ci chore revert): " s)
    if (length(s) > 72) bad("subject is " length(s) " characters; keep it to 72")
    if (s ~ /\.$/) bad("subject ends with a period")
    if (s ~ /\(#[0-9]+\)$/ && pr) bad("leave the PR number out of the title; GitHub adds it")
    if (last >= 2 && line[2] !~ /^[ \t]*$/) bad("leave a blank line after the subject")

    # trailers: the last paragraph, when every line in it is Key: value
    tstart = last + 1
    for (i = last; i > 2 && line[i] !~ /^[ \t]*$/; i--) ;
    para = i + 1
    all = (para <= last)
    for (i = para; i <= last; i++) if (line[i] !~ /^[A-Za-z][A-Za-z0-9-]*: [^ ]/ && line[i] !~ /^BREAKING CHANGE: /) all = 0
    if (all && para > 2) tstart = para

    body = 0
    for (i = 3; i <= last; i++) {
      l = line[i]
      if (i < tstart && l !~ /^[ \t]*$/) body++
      if (length(l) > 72 && l !~ /https?:\/\// && i < tstart) bad("line " i " is " length(l) " characters; wrap at 72")
      if (!pr) continue
      if (l ~ /^#+ /)                                 bad("line " i ": no headings; the description is a commit body")
      if (l ~ /^[ \t]*([-*+]|[0-9]+\.) / && i < tstart) bad("line " i ": no lists; write prose, put details in a PR comment")
      if (l ~ /^[ \t]*- \[[ xX]\]/)                    bad("line " i ": no checklists")
      if (l ~ /^```/)                                 bad("line " i ": no code blocks or logs")
      if (l ~ /Generated with|<!--/)                  bad("line " i ": no generated footers or HTML comments")
      if (l ~ /^Requested-by: Name$/)                 bad("line " i ": fill in or remove the template trailer")
      if (tolower(l) ~ /^co-authored-by:/)            bad("line " i ": no Co-authored-by trailers (CONTRIBUTING.md)")
    }
    if (pr && body == 0)  bad("the description is empty; say what changed and why in 2 to 6 lines")
    if (pr && body > 10)  bad("the description has " body " lines; keep it to 2 to 6 and move detail to a PR comment")
    exit n > 0
  }'
