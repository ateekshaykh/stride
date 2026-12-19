"""How an AI answer that names a brand treats it (visibility.py). "Named" is plain text matching, so "avoid Acme" counts the
same as "we recommend Acme"; this says which it was, and changes no count. One request per answer, to Jev."""
from typing import Any

import jev

RECOMMENDED, MENTIONED, CRITICISED, OTHER, UNCLEAR = 'recommended', 'mentioned', 'criticised', 'different', 'unclear'
OPTIONS = {
    RECOMMENDED: 'Puts it forward as a good option for the person asking',
    MENTIONED: 'Names it without recommending it or advising against it, for example as the thing being replaced or '
               'connected to',
    CRITICISED: 'Advises against it, or mainly describes its drawbacks',
    OTHER: 'The name there means something else: another company or product, or an ordinary word',
}
QUESTION = 'How does `answer` treat the company `brand`, whose website is `website`?'
SURE = 0.7
MAX_ANSWER_CHARS = 8000
MAX_ABOUT_CHARS = 400


def judge(brand: str, website: str, about: str, other_names: list[str], answer: str) -> dict[str, str] | None:
    """{'role', 'model'}, or None when Jev could not be asked. `about` is what the brand's site says it does: without it,
    a different company that shares the name is easily taken for this one."""
    state: dict[str, Any] = {'brand': brand, 'website': website, 'answer': answer[:MAX_ANSWER_CHARS]}
    if about:
        state['what_the_brand_does'] = about[:MAX_ABOUT_CHARS]
    if other_names:
        state['other_names'] = other_names
    picked = jev.picked(jev.ask(state, {'role': jev.choice(QUESTION, OPTIONS)}), 'role')
    if picked is None or picked[0] not in OPTIONS:
        return None
    return {'role': picked[0] if picked[1] >= SURE else UNCLEAR, 'model': jev.label()}
