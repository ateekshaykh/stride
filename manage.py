"""Account management. There is no public sign-up; accounts are made here.

    python manage.py create-user alice@example.com
    python manage.py set-password alice@example.com
    python manage.py delete-user alice@example.com
    python manage.py list-users
    python manage.py sentry-test        # sends one test event to the SENTRY_DSN in your environment

Passwords are asked for with a hidden prompt (not as an argument, which would end up in your shell
history). For scripts, --password-stdin reads the password from the first line of standard input.
In Docker: docker exec -it <container> python manage.py create-user EMAIL
"""
import argparse
import getpass
import sys

import app as webapp


def ask_new_password(from_stdin=False):
    if from_stdin:
        return sys.stdin.readline().rstrip('\r\n')
    password = getpass.getpass('Password: ')
    if password != getpass.getpass('Again: '):
        raise webapp.AccountError('The two passwords do not match.')
    return password


def send_test_event():
    """Sends one message to the configured Sentry and says whether the SDK managed to deliver it."""
    import os

    import sentry_sdk

    if not os.environ.get('SENTRY_DSN', '').strip():
        print('SENTRY_DSN is not set, so there is nothing to test. Set it (see .env.example) and run this again.',
              file=sys.stderr)
        return 1
    # SENTRY_DEBUG makes the SDK print what it does, including a refused or failed delivery.
    if not webapp.monitoring.init_monitoring({**os.environ, 'SENTRY_DEBUG': '1'}):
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
    commands.add_parser('sentry-test')
    args = parser.parse_args(argv)

    webapp.prepare_database()
    with webapp.app.app_context():
        try:
            if args.command == 'create-user':
                user, claimed = webapp.create_user(args.email, ask_new_password(args.password_stdin))
                print(f'Created {user.email}.')
                if claimed:
                    print(f'It now owns the {claimed} existing record(s) that had no owner.')
            elif args.command == 'set-password':
                webapp.set_user_password(args.email, ask_new_password(args.password_stdin))
                print('Password changed; that account was signed out everywhere.')
            elif args.command == 'delete-user':
                answer = input(f'Delete {args.email} and everything it owns? Type the email to confirm: ')
                if webapp.normalize_email(answer) != webapp.normalize_email(args.email):
                    print('Not confirmed; nothing deleted.')
                    return 1
                print(f'Deleted the account and {webapp.delete_user(args.email)} analysis record(s).')
            elif args.command == 'sentry-test':
                return send_test_event()
            else:
                for user in webapp.User.query.order_by(webapp.User.id):
                    print(f'{user.id}\t{user.email}\tcreated {user.created_at:%Y-%m-%d}')
        except webapp.AccountError as exc:
            print(f'Error: {exc}', file=sys.stderr)
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
