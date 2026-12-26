import os
import sys
import threading
import time

from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = 'core'

    def ready(self):
        # Only start the background scheduler when actually running the dev
        # server (not during migrate/makemigrations/shell/etc.), and only in
        # the real worker process — Django's autoreloader spawns a second
        # process, and RUN_MAIN is only set to 'true' in that real one.
        if 'runserver' not in sys.argv:
            return
        if os.environ.get('RUN_MAIN') != 'true':
            return

        def _loop():
            # Wait a moment for the app registry / DB connections to settle.
            time.sleep(5)
            from django.core.management import call_command
            from django.db import close_old_connections
            while True:
                # A fresh database connection each time, so a MySQL restart
                # in XAMPP doesn't break the checker until runserver restarts
                close_old_connections()
                try:
                    # verbosity=0: print only when something happens
                    call_command('check_reservations', verbosity=0)
                except Exception as e:
                    print(f"[check_reservations scheduler] error: {e}")
                finally:
                    close_old_connections()
                time.sleep(60)  # run every 1 minute

        thread = threading.Thread(target=_loop, daemon=True)
        thread.start()
        print(" No-show reservation checker started (runs every 60 seconds in the background).")