"""Checks how Jev reads the way an answer treats a brand (brand_role.py) against cases someone has labelled by hand.

    python scripts/calibrate_brand_roles.py

scripts/brand_role_labels.json holds AI answers ("real" ones from the search AI visibility uses, "written" ones for what
those did not produce) and, for each brand in them: "recommended", "mentioned" (neither recommended nor advised
against), "criticised" or "different" (the name means something else there). Label before looking at the results, and
leave a brand out when a reasonable reader could answer either way. Prints how often Jev was right, wrong or unsure, then
every disagreement. Needs TYPESAFE_API_KEY in .env; its calls are not counted against TYPESAFE_CALLS_PER_DAY/_MONTH."""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import brand_role  # noqa: E402
import config  # noqa: E402,F401  (loads .env)
import jev  # noqa: E402


def main():
    if not jev.is_configured():
        raise SystemExit('Set TYPESAFE_API_KEY in .env first.')
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'brand_role_labels.json'), encoding='utf-8') as handle:
        labels = json.load(handle)

    def ask(case):
        judged = brand_role.judge(case['brand'], case['website'], case['about'], [], labels['answers'][case['answer']])
        return judged['role'] if judged else 'unanswered'

    with ThreadPoolExecutor(8) as pool:
        said = list(pool.map(ask, labels['cases']))
    for source in ('real', 'written'):
        pairs = [(case, role) for case, role in zip(labels['cases'], said, strict=True) if case['source'] == source]
        right = sum(role == case['role'] for case, role in pairs)
        unsure = sum(role in (brand_role.UNCLEAR, 'unanswered') for _case, role in pairs)
        print(f'{source:8} {len(pairs):3} cases: right {right}, wrong {len(pairs) - right - unsure}, unsure {unsure}')
    for case, role in zip(labels['cases'], said, strict=True):
        if role != case['role']:
            print(f'   {case["brand"]:26} label {case["role"]:12} Jev {role:12} ({case["answer"]})')


if __name__ == '__main__':
    main()
