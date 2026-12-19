"""Checks how Jev reads the way an answer treats the other names in it (brand_role.judge_names) against hand labels.

    python scripts/calibrate_name_roles.py

Uses scripts/brand_role_labels.json: the names in "name_cases", and those in "cases" that are not "different" (a name
taken from an answer cannot mean something else there). All the names labelled in one answer are asked in one request,
as a run does. Label before looking at the results, and leave a name out when a reasonable reader could answer either
way. Prints how often Jev was right, wrong or unsure, every disagreement, and how many warned-against names it would
have listed as recommended, which should be none. Needs TYPESAFE_API_KEY in .env; its calls are not counted against
TYPESAFE_CALLS_PER_DAY/_MONTH."""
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
    wanted = {}  # answer id -> {name: label}
    for case in labels['cases']:
        if case['role'] != brand_role.OTHER:
            wanted.setdefault(case['answer'], {})[case['brand']] = case['role']
    for case in labels['name_cases']:
        wanted.setdefault(case['answer'], {})[case['name']] = case['role']

    def ask(answer_id):
        judged = brand_role.judge_names(labels['answers'][answer_id], list(wanted[answer_id]))
        return judged['roles'] if judged else {}

    with ThreadPoolExecutor(8) as pool:
        said = dict(zip(wanted, pool.map(ask, wanted), strict=True))
    pairs = [(answer_id, name, label, said[answer_id].get(name, 'unanswered'))
             for answer_id, names in wanted.items() for name, label in names.items()]
    right = sum(label == role for _a, _n, label, role in pairs)
    unsure = sum(role in (brand_role.UNCLEAR, 'unanswered') for _a, _n, _label, role in pairs)
    bad = sum(label == brand_role.CRITICISED and role == brand_role.RECOMMENDED for _a, _n, label, role in pairs)
    print(f'{len(pairs)} names in {len(wanted)} answers: right {right}, wrong {len(pairs) - right - unsure}, unsure {unsure}')
    print(f'warned against but listed as recommended: {bad}')
    for answer_id, name, label, role in pairs:
        if role != label:
            print(f'   {name:26} label {label:12} Jev {role:12} ({answer_id})')


if __name__ == '__main__':
    main()
