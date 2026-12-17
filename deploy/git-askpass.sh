#!/bin/sh
# Git HTTPS credential helper; token comes from the private service environment.
case "$1" in
  *Username*) printf '%s\n' x-access-token ;;
  *Password*) printf '%s\n' "$GH_TOKEN" ;;
  *) exit 1 ;;
esac
