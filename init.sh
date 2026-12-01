#!/bin/bash
# Clone the repos a local run needs next to this one (see README, Requirements).
#
#   ./init.sh                 # into the parent directory of this repo
#   ./init.sh --dir ~/work    # elsewhere
#
# A repo that is already there is left as it is (not fetched, not switched), so local work is never touched.
# UCPP_GIT_BASE overrides the remote base (default https://github.dowjones.net/newswires-nss).

set -e
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
TARGET_DIR="$(dirname "${SCRIPT_DIR}")"
GIT_BASE="${UCPP_GIT_BASE:-https://github.dowjones.net/newswires-nss}"

while [ $# -gt 0 ]; do
    case "$1" in
        --dir) TARGET_DIR="$2"; shift 2 ;;
        -h|--help) sed -n '2,8p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done

# repo branch
REPOS="
ucpp-files-test-automation  develop
ucpp-management             develop
ucpp-normalizer             develop
ucpp-enricher               develop
ucpp-jsonlogic-net          develop
ucpp-xmlprocessor           develop
ucpp-jsonprocessor          develop
ucpp-tableparse             develop
ucpp-parser-table-parse     feature/managed-tableparser
ucpp-table-parse-lib        feature/local-ubuntu-build-test
"

mkdir -p "${TARGET_DIR}"
failed=0
while read -r repo branch; do
    [ -z "${repo}" ] && continue
    dir="${TARGET_DIR}/${repo}"
    if [ -e "${dir}" ]; then
        echo "${repo}: exists, left as is ($(git -C "${dir}" branch --show-current 2>/dev/null || echo 'not a git repo'))"
        continue
    fi
    echo "${repo}: cloning ${branch}"
    if ! git clone --quiet --branch "${branch}" "${GIT_BASE}/${repo}.git" "${dir}"; then
        echo "${repo}: clone failed" >&2
        failed=1
    fi
done <<< "${REPOS}"

if [ ${failed} -ne 0 ]; then
    exit 1
fi
echo
echo "Next: build libTableParser.so in ${TARGET_DIR}/ucpp-table-parse-lib (build*/LIBRARY/TABLE_PARSER/), then ./run.sh"
