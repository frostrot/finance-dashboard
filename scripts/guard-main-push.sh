#!/bin/sh
# Git pre-push hook: blocks pushes to main (or master) unless the person explicitly allows it for one push:
#   FINBOARD_ALLOW_MAIN_PUSH=1 git push origin main
# Everyone else, AI assistants included, pushes a branch and opens a pull request.
[ "${FINBOARD_ALLOW_MAIN_PUSH-}" = 1 ] && exit 0
while read -r local_ref local_sha remote_ref remote_sha; do
  case "$remote_ref" in
    refs/heads/main|refs/heads/master)
      echo "pre-push: direct pushes to ${remote_ref#refs/heads/} are blocked. Push a branch and open a pull request." >&2
      echo "pre-push: (repo owner only: FINBOARD_ALLOW_MAIN_PUSH=1 git push ...)" >&2
      exit 1 ;;
  esac
done
exit 0
