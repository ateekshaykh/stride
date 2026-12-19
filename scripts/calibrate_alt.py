"""Checks how Jev judges whether alt text describes its image (alt_link_checks.py) against hand labels.

    python scripts/calibrate_alt.py

scripts/alt_labels.json holds, for images on public pages, their address, an alt text and whether it "fits" the image or
is "wrong" for it (a slogan, say, or another picture's alt), in two sets: "tune", used to choose the question's wording,
and "holdout", used only to check it. Label by looking at the image before looking at the results, and leave a pair out
when a reasonable reader could answer either way. Only the addresses are kept, not the pictures, so an image that has
since moved is skipped. Prints right, wrong and unsure for each set, then every pair Jev did not get right. What matters
most is that no fitting alt text is called wrong, since that is what the report would warn about. Needs TYPESAFE_API_KEY
in .env; its calls are not counted against TYPESAFE_CALLS_PER_DAY/_MONTH."""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import alt_link_checks  # noqa: E402
import config  # noqa: E402,F401  (loads .env)
import jev  # noqa: E402


def ask(case):
    """What Jev says of the pair, or None when the image could not be had or Jev did not answer."""
    data = alt_link_checks._download(case['image'])
    picture = alt_link_checks.prepare(data) if data else None
    return alt_link_checks.fit_probability(picture, case['alt']) if picture else None


def said(chance):
    if chance >= alt_link_checks.SURE_YES:
        return 'fits'
    return 'wrong' if chance <= alt_link_checks.SURE_NO else 'unsure'


def main():
    if not jev.is_configured():
        raise SystemExit('Set TYPESAFE_API_KEY in .env first.')
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'alt_labels.json'), encoding='utf-8') as handle:
        cases = json.load(handle)
    with ThreadPoolExecutor(8) as pool:
        chances = list(pool.map(ask, cases))
    answered = [(case, chance) for case, chance in zip(cases, chances, strict=True) if chance is not None]
    print(f'{len(answered)} of {len(cases)} pairs judged on {jev.model()}')
    for group in ('tune', 'holdout'):
        for label in ('fits', 'wrong'):
            verdicts = [said(chance) for case, chance in answered if case['set'] == group and case['label'] == label]
            right, unsure = verdicts.count(label), verdicts.count('unsure')
            print(f'  {group:8} {label:6} {len(verdicts):3}: right {right}, wrong {len(verdicts) - right - unsure}, unsure {unsure}')
    for case, chance in answered:
        if said(chance) != case['label']:
            print(f'     {case["set"]:8} label {case["label"]:6} Jev {chance:.2f}  {case["alt"][:70]}')


if __name__ == '__main__':
    main()
