"""Account management. There is no public sign-up; accounts are made here.

    python manage.py create-user alice@example.com
    python manage.py set-password alice@example.com
    python manage.py delete-user alice@example.com
    python manage.py list-users
    python manage.py disable-2fa alice@example.com   # for someone who lost their phone and recovery codes
    python manage.py sentry-test        # sends one test event to the SENTRY_DSN in your environment
    python manage.py backup [--to DIR] [--keep N]   # a consistent snapshot of the database, while the app runs
    python manage.py restore FILE       # replaces the database with a backup; stop the app first
    python manage.py apply-erasures     # after restoring by other means (pg_restore): removes accounts deleted since
    python manage.py db-migrate "add favorite_color to user"   # after changing a model, write the migration

Passwords are asked for with a hidden prompt (not as an argument, which would end up in your shell
history). For scripts, --password-stdin reads the password from the first line of standard input.
In Docker: docker exec -it <container> python manage.py create-user EMAIL
"""
import argparse
import getpass
import sys

import accounts
import app  # noqa: F401  (loads every module, so all the tables and hooks exist)
import backup
import config
import monitoring
import schema
from core import app as flask_app
from core import db
from models import User


def ask_new_password(from_stdin=False):
    if from_stdin:
        return sys.stdin.readline().rstrip('\r\n')
    password = getpass.getpass('Password: ')
    if password != getpass.getpass('Again: '):
        raise accounts.AccountError('The two passwords do not match.')
    return password


def make_backup(args):
    import os
    from pathlib import Path

    try:
        source = backup.database_path(db.engine)
        directory = Path(args.to or os.environ.get('BACKUP_DIR') or source.parent / 'backups')
        path = backup.create_backup(source, directory, keep=args.keep)
    except backup.BackupError as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 1
    print(f'Backed up to {path} ({path.stat().st_size:,} bytes), checked with SQLite\'s integrity check.')
    print('The file holds password hashes and the session key: keep it somewhere private, and a copy off this machine.')
    return 0


def restore(args):
    try:
        target = backup.database_path(db.engine)
        backup.verify_database(args.file)  # refuse a bad file before asking anyone anything
        if not args.yes:
            print(f'This replaces {target} with {args.file}.')
            print('Stop the app first: restoring under a running server can corrupt it.')
            if input('Type "restore" to go ahead: ').strip().lower() != 'restore':
                print('Not confirmed; nothing changed.')
                return 1
        db.engine.dispose()  # let go of the file before it is replaced
        safety = backup.restore_backup(args.file, target)
    except backup.BackupError as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 1
    print(f'Restored {target} from {args.file}.')
    log = backup.erasure_log_path(db.engine, config.ERASURE_LOG)
    if log and log.is_file():
        schema.prepare_database()  # the backup may predate the current tables
        removed = accounts.reapply_erasures(log)
        if removed:
            print(f'Removed {removed} account(s) that were deleted after this backup was taken.')
    if safety:
        print(f'The database it replaced is kept as {safety} (delete it once you are happy).')
    print('Start the app again; it upgrades the database if the backup is from an older version.')
    return 0


def apply_erasures():
    """Removes the accounts deleted since a database was restored by other means (pg_restore, a copied file).
    `manage.py restore` does this by itself for SQLite."""
    log = backup.erasure_log_path(db.engine, config.ERASURE_LOG)
    if not log:
        print('Error: there is no erasure log for this database. Set ERASURE_LOG to the file the app writes.', file=sys.stderr)
        return 1
    if not log.is_file():
        print(f'Nothing to apply: {log} does not exist.')
        return 0
    print(f'Removed {accounts.reapply_erasures(log)} account(s) that were deleted after this database was backed up.')
    return 0


def make_migration(args):
    """Writes a new file under migrations/versions/ for whatever changed in the models since the
    last migration. Review it (autogenerate misses some things — renames, check constraints) and
    commit it; prepare_database() applies it on every start from then on, like any other."""
    from flask_migrate import migrate as _migrate
    _migrate(directory='migrations', message=args.message)
    return 0


def send_test_event():
    """Sends one message to the configured Sentry and says whether the SDK managed to deliver it."""
    import os

    import sentry_sdk

    if not os.environ.get('SENTRY_DSN', '').strip():
        print('SENTRY_DSN is not set, so there is nothing to test. Set it (see .env.example) and run this again.',
              file=sys.stderr)
        return 1
    # SENTRY_DEBUG makes the SDK print what it does, including a refused or failed delivery.
    if not monitoring.init_monitoring({**os.environ, 'SENTRY_DEBUG': '1'}):
        print('Monitoring could not start; see the message above.', file=sys.stderr)
        return 1
    event_id = sentry_sdk.capture_message('Test event from "manage.py sentry-test"', level='info')
    delivered = sentry_sdk.flush(timeout=15)
    print(f'Event {event_id} queued. Look for it in your Sentry project within a minute; the SDK log above '
          'says if the server refused it (for example a wrong key or project).')
    return 0 if delivered is None or delivered else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('create-user', 'set-password'):
        command = commands.add_parser(name)
        command.add_argument('email')
        command.add_argument('--password-stdin', action='store_true', help='read the password from stdin')
    commands.add_parser('delete-user').add_argument('email')
    commands.add_parser('list-users')
    commands.add_parser('disable-2fa').add_argument('email')
    commands.add_parser('sentry-test')
    commands.add_parser('apply-erasures')
    backup_command = commands.add_parser('backup')
    backup_command.add_argument('--to', help='directory for the backup (default: BACKUP_DIR, else "backups" beside the database)')
    backup_command.add_argument('--keep', type=int, help='afterwards, keep only this many backups in that directory')
    restore_command = commands.add_parser('restore')
    restore_command.add_argument('file')
    restore_command.add_argument('--yes', action='store_true', help='do not ask for confirmation')
    migrate_command = commands.add_parser('db-migrate')
    migrate_command.add_argument('message', help='a short description of the model change, for the filename')
    args = parser.parse_args(argv)

    if args.command == 'restore':
        with flask_app.app_context():  # no prepare_database(): that would open the file about to be replaced
            return restore(args)
    schema.prepare_database()
    with flask_app.app_context():
        try:
            if args.command == 'create-user':
                user, claimed = accounts.create_user(args.email, ask_new_password(args.password_stdin))
                print(f'Created {user.email}.')
                if claimed:
                    print(f'It now owns the {claimed} existing record(s) that had no owner.')
            elif args.command == 'set-password':
                accounts.set_user_password(args.email, ask_new_password(args.password_stdin))
                print('Password changed; that account was signed out everywhere.')
            elif args.command == 'delete-user':
                answer = input(f'Delete {args.email} and everything it owns? Type the email to confirm: ')
                if accounts.normalize_email(answer) != accounts.normalize_email(args.email):
                    print('Not confirmed; nothing deleted.')
                    return 1
                print(f'Deleted the account and {accounts.delete_user(args.email)} analysis record(s).')
            elif args.command == 'disable-2fa':
                user = User.query.filter_by(email=accounts.normalize_email(args.email)).first()
                if not user:
                    raise accounts.AccountError(f'No account for {args.email}.')
                accounts.turn_off_two_factor(user)
                print('Two-factor sign-in is off for that account; they can turn it on again from their Security page.')
            elif args.command == 'sentry-test':
                return send_test_event()
            elif args.command == 'apply-erasures':
                return apply_erasures()
            elif args.command == 'backup':
                return make_backup(args)
            elif args.command == 'db-migrate':
                return make_migration(args)
            else:
                for user in User.query.order_by(User.id):
                    print(f'{user.id}\t{user.email}\tcreated {user.created_at:%Y-%m-%d}')
        except accounts.AccountError as exc:
            print(f'Error: {exc}', file=sys.stderr)
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
