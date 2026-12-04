#!/usr/bin/env bash
# Install Playwright's Chromium and its system packages, bounded and retried
# (backlog item 74).
#
# `playwright install --with-deps chromium` runs apt-get for Chromium's system
# libraries on every run. When the Ubuntu mirror is slow, one attempt has eaten
# the whole 15-minute job (ui-e2e on #197, ui-e2e-replicas on #195 and #199)
# before any test started. Here each part has its own limit and is tried once
# more, so a slow mirror fails fast or recovers instead of cancelling the job.
#
# The system packages are installed by `playwright install-deps` run as root,
# under a `timeout` that is itself root (`sudo -n timeout ...`): a timeout
# running as the runner user cannot signal the root apt-get that sudo starts,
# which would keep running and hold the apt/dpkg lock against the retry. The
# browser (`playwright install chromium`) runs as the runner user, into the
# cache `~/.cache/ms-playwright` the workflow restores.
#
# `sudo <abs path to python>` works on GitHub-hosted runners because the tool
# cache's Python is linked with an rpath into /opt/hostedtoolcache; sudo drops
# the LD_LIBRARY_PATH setup-python exports (actions/setup-python#871). On a
# self-hosted runner without that, both attempts fail fast with
# "libpython3.11.so.1.0: cannot open shared object file".
#
# Limits, per attempt: system packages INSTALL_CHROMIUM_DEPS_MIN (default 4),
# browser INSTALL_CHROMIUM_BROWSER_MIN (default 1), plus at most 1 minute to
# repair dpkg before a retry; two attempts fit in the step's 12-minute limit.
# Two attempts in all; a part that succeeded is not run again. Exit 0 on success, 1 otherwise.
set -u

deps_min="${INSTALL_CHROMIUM_DEPS_MIN:-4}"
browser_min="${INSTALL_CHROMIUM_BROWSER_MIN:-1}"
python_bin="$(command -v "${INSTALL_CHROMIUM_PYTHON:-python}")" || {
  echo "::error title=Chromium install::no python on PATH"; exit 1; }

# How to run a command as root: nothing if we already are, else `sudo -n`
# (passwordless on hosted runners). Tests override it.
if [ -n "${INSTALL_CHROMIUM_AS_ROOT+set}" ]; then
  read -r -a as_root <<< "$INSTALL_CHROMIUM_AS_ROOT"
elif [ "$(id -u)" = 0 ]; then
  as_root=()
else
  as_root=(sudo -n)
fi

deps_ok=0
browser_ok=0
for attempt in 1 2; do
  echo "Chromium install, attempt ${attempt} of 2"
  if [ "$deps_ok" = 0 ]; then
    if "${as_root[@]}" timeout --kill-after=20s "${deps_min}m" \
         "$python_bin" -m playwright install-deps chromium; then
      deps_ok=1
    else
      echo "::warning title=Chromium install::system packages, attempt ${attempt}, failed or ran over ${deps_min} min (slow apt mirror?)"
      if [ "$attempt" -eq 1 ]; then
        "${as_root[@]}" timeout --kill-after=10s 1m dpkg --configure -a || true
      fi
      continue
    fi
  fi
  if timeout --kill-after=20s "${browser_min}m" \
       "$python_bin" -m playwright install chromium; then
    browser_ok=1
    break
  fi
  echo "::warning title=Chromium install::browser download, attempt ${attempt}, failed or ran over ${browser_min} min"
done

if [ "$deps_ok" = 1 ] && [ "$browser_ok" = 1 ]; then
  exit 0
fi
echo "::error title=Chromium install::two attempts failed; the tests did not run (an install problem, not a test failure)"
exit 1
