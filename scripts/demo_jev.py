"""Shows the "Direct-answer content" check both ways on four sample pages: counting words, and asking Jev.

    python scripts/demo_jev.py

Needs TYPESAFE_API_KEY in .env. Makes four Jev calls, which are not counted against TYPESAFE_CALLS_PER_DAY/_MONTH."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bs4 import BeautifulSoup  # noqa: E402

import config  # noqa: E402,F401  (loads .env)
import geo_checks  # noqa: E402
import jev  # noqa: E402

PAGE = "<title>Joe's Plumbing - Pune</title><main><p>{}</p></main>"
SAMPLES = [
    ('Short and clear', 'We fix leaking pipes and blocked drains in Pune, usually the same day.'),
    ('Long and clear', "Joe's Plumbing fixes leaking pipes, blocked drains and broken taps for homes and shops across "
                       'Pune, usually on the same day you call us, seven days a week.'),
    ('About bananas', 'Bananas are a popular yellow fruit grown in warm countries. They are sweet, soft and easy to '
                      'peel, and many people like to eat them with breakfast every morning.'),
    ('Empty marketing talk', 'Welcome to our website. We are passionate about excellence and committed to delivering '
                             'value. Our journey began with a dream, and today we continue to strive for greatness together.'),
]


def main():
    if not jev.is_configured():
        raise SystemExit('Set TYPESAFE_API_KEY in .env first.')
    ask_jev = jev.direct_answer_probability
    print("Page title: Joe's Plumbing - Pune")
    for name, text in SAMPLES:
        soup = BeautifulSoup(PAGE.format(text), 'html.parser')
        jev.direct_answer_probability = lambda title, paragraphs: None  # no answer: the check counts words
        counted = geo_checks._check_direct_answer(soup)['status']
        jev.direct_answer_probability = ask_jev
        judged = geo_checks._check_direct_answer(soup)
        verdict = judged['status'].upper() if 'Jev' in judged['detail'] else 'NO ANSWER (see the warning above)'
        print(f'\n{name}: "{text}"')
        print(f'  Counting words: {counted.upper()}')
        print(f'  Asking Jev:     {verdict}')
        if 'Jev' in judged['detail']:
            print(f'  {judged["detail"]}')


if __name__ == '__main__':
    main()
