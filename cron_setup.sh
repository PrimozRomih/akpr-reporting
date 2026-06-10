#!/usr/bin/env bash
# Sets up a weekly cron job: every Monday at 08:00
# Run once: bash cron_setup.sh

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_PYTHON="$SCRIPT_DIR/venv/bin/python"
MAIN_SCRIPT="$SCRIPT_DIR/main.py"
LOG_FILE="$SCRIPT_DIR/logs/report.log"

# Ensure logs directory exists
mkdir -p "$SCRIPT_DIR/logs"

# The cron expression: minute hour day month weekday
# 0 8 * * 1 = every Monday at 08:00
CRON_EXPR="0 8 * * 1"
CRON_CMD="cd $SCRIPT_DIR && $VENV_PYTHON $MAIN_SCRIPT >> $LOG_FILE 2>&1"
CRON_LINE="$CRON_EXPR $CRON_CMD"

# Check if already installed
if crontab -l 2>/dev/null | grep -qF "$MAIN_SCRIPT"; then
    echo "Cron job already exists. Current crontab:"
    crontab -l | grep "$MAIN_SCRIPT"
    echo ""
    echo "To remove it: crontab -e (then delete the line)"
    exit 0
fi

# Append to existing crontab (or create new)
( crontab -l 2>/dev/null; echo "$CRON_LINE" ) | crontab -

echo "Cron job installed successfully."
echo ""
echo "Schedule: Every Monday at 08:00"
echo "Command:  $CRON_CMD"
echo "Log file: $LOG_FILE"
echo ""
echo "Verify with: crontab -l"
echo "Remove with: crontab -e"
