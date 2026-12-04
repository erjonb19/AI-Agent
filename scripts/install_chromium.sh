#!/usr/bin/env bash
# Install Playwright's Chromium and its system packages, bounded and retried
# (backlog item 74).
#
# `playwright install --with-deps chromium` runs apt-get for Chromium's system
# libraries on every run. When the Ubuntu mirror is slow, one attempt has eaten
# the whole 15-minute job (ui-e2e on #197, ui-e2e-replicas on #195 and #199)
# before any test started. Each attempt here is cut off after
# PLAYWRIGHT_INSTALL_ATTEMPT_MIN minutes (default 5) and tried once more, so a
# slow mirror fails fast or recovers instead of cancelling the job.
#
# GNU timeout signals the whole process group (python, node, sudo, apt-get).
# A killed apt run can leave dpkg half-configured, so it is repaired before the
# retry. Exit 0 on success, 1 after two failed attempts.
set -u

attempt_min="${PLAYWRIGHT_INSTALL_ATTEMPT_MIN:-5}"
python_bin="${PYTHON:-python}"

for attempt in 1 2; do
  echo "Chromium install, attempt ${attempt} of 2 (limit ${attempt_min} min)"
  if timeout --kill-after=30s "${attempt_min}m" \
       "$python_bin" -m playwright install --with-deps chromium; then
    exit 0
  fi
  echo "::warning title=Chromium install::attempt ${attempt} failed or ran over ${attempt_min} min (slow apt mirror?)"
  if [ "$attempt" -eq 1 ] && command -v dpkg >/dev/null 2>&1; then
    sudo -n dpkg --configure -a || true
  fi
done

echo "::error title=Chromium install::two attempts failed; the tests did not run (an install problem, not a test failure)"
exit 1
