#!/bin/bash
# Double-click launcher for Keymeleon on macOS.
# Finds a modern Python (3.10+), installs the libraries the first time,
# then starts keymeleon.py from this same folder.

cd "$(dirname "$0")" || exit 1

pause_and_exit() {
    echo
    read -r -p "Press Enter to close this window..."
    exit "${1:-1}"
}

# Look for a python.org / Homebrew Python, newest first. Apple's built-in
# /usr/bin/python3 (3.9) is deliberately skipped: its packages won't install.
PY=""
for candidate in \
    /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.10/bin/python3 \
    /usr/local/bin/python3.14 /usr/local/bin/python3.13 /usr/local/bin/python3.12 \
    /opt/homebrew/bin/python3.14 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12; do
    if [ -x "$candidate" ] && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        PY="$candidate"
        break
    fi
done

if [ -z "$PY" ]; then
    echo "Keymeleon needs Python 3.10 or newer, and only Apple's old Python was found."
    echo
    echo "Opening python.org: download the macOS installer, run it,"
    echo "then double-click 'Start Keymeleon' again."
    open "https://www.python.org/downloads/macos/"
    pause_and_exit 1
fi

echo "Using $("$PY" --version) at $PY"

if ! "$PY" -c 'import tkinter' 2>/dev/null; then
    ver="$("$PY" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
    echo "This Python has no Tkinter (window toolkit)."
    echo "If it's Homebrew Python, run:  brew install python-tk@$ver"
    echo "then start Keymeleon again."
    pause_and_exit 1
fi

# Keep Keymeleon's libraries in a private environment inside this folder
# (.venv). Homebrew's Python refuses system-wide pip installs, and this way
# nothing else on the Mac is touched.
VENV="$PWD/.venv"
if [ ! -x "$VENV/bin/python" ]; then
    echo "First run: creating Keymeleon's private Python environment..."
    if ! "$PY" -m venv "$VENV"; then
        echo "Couldn't create the environment. Copy the messages above and send them over."
        pause_and_exit 1
    fi
fi
VPY="$VENV/bin/python"

if ! "$VPY" -c 'import pyautogui, customtkinter' 2>/dev/null; then
    echo "Installing pyautogui and customtkinter (about a minute, first run only)..."
    if ! "$VPY" -m pip install --upgrade pip pyautogui customtkinter; then
        echo
        echo "Installing the libraries failed. Copy the messages above and send them over."
        pause_and_exit 1
    fi
fi

echo "Starting Keymeleon... (closing this window quits the app)"
"$VPY" keymeleon.py
status=$?
if [ $status -ne 0 ]; then
    echo
    echo "Keymeleon exited with an error (code $status). Copy the messages above and send them over."
    pause_and_exit $status
fi
