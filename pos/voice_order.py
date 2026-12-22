import re
import unicodedata
from difflib import SequenceMatcher


NUMBER_WORDS = {
    'wahed': 1,
    'wahd': 1,
    'whda': 1,
    'wahda': 1,
    'واحد': 1,
    'وحدة': 1,
    'wa7ed': 1,
    'joj': 2,
    'zouj': 2,
    'جوج': 2,
    'zuj': 2,
    'tlata': 3,
    'talata': 3,
    'ثلاثة': 3,
    'ثلاتة': 3,
    'tlat': 3,
    'rb3a': 4,
    'rba3a': 4,
    'rbe3a': 4,
    'ربعة': 4,
    'arba3a': 4,
    'khmssa': 5,
    'خمسة': 5,
    'setta': 6,
    'sitta': 6,
    'ستة': 6,
    'seb3a': 7,
    'sb3a': 7,
    'سبعة': 7,
    'tmnya': 8,
    'tmanya': 8,
    'تمانية': 8,
    'ts3a': 9,
    'tes3a': 9,
    'تسعة': 9,
    '3achra': 10,
    'achra': 10,
    'عشرة': 10,
}

ARABIC_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')


def normalize_text(value):
    value = unicodedata.normalize('NFKD', value or '').translate(ARABIC_DIGITS).lower()
    value = ''.join(char for char in value if not unicodedata.combining(char))
    value = value.replace('أ', 'ا').replace('إ', 'ا').replace('آ', 'ا').replace('ى', 'ي')
    value = re.sub(r'[،؛.!؟]+', ',', value)
    value = re.sub(r'\s+', ' ', value)
    return value.strip(' ,')


def _quantity_and_product(segment):
    segment = normalize_text(segment)
    if not segment:
        return None, ''

    match = re.match(r'^(\d+)\s+(.+)$', segment)
    if match:
        return int(match.group(1)), match.group(2).strip()

    tokens = segment.split()
    first = tokens[0]
    if first in NUMBER_WORDS and len(tokens) > 1:
        return NUMBER_WORDS[first], ' '.join(tokens[1:])

    return 1, segment


def _segments(transcript):
    normalized = normalize_text(transcript)
    normalized = re.sub(r'\s+(?:و|w|and)\s+', ',', normalized)
    segments = []
    for comma_segment in normalized.split(','):
        tokens = comma_segment.split()
        current = []
        for token in tokens:
            is_quantity = token.isdigit() or token in NUMBER_WORDS
            if is_quantity and current:
                segments.append(' '.join(current))
                current = []
            current.append(token)
        if current:
            segments.append(' '.join(current))
    return [segment.strip() for segment in segments if segment.strip()]


def _aliases(product):
    raw_aliases = getattr(product, 'voice_aliases', '') or ''
    return [product.name, *re.split(r'[,;\n]+', raw_aliases)]


def _match_product(product_text, products):
    normalized_text = normalize_text(product_text)
    scored = []
    for product in products:
        for alias in _aliases(product):
            normalized_alias = normalize_text(alias)
            if not normalized_alias:
                continue
            if normalized_text == normalized_alias:
                score = 1.0
            elif normalized_text in normalized_alias or normalized_alias in normalized_text:
                score = 0.88
            else:
                score = SequenceMatcher(None, normalized_text, normalized_alias).ratio()
            scored.append((score, product))

    scored.sort(key=lambda result: result[0], reverse=True)
    if not scored or scored[0][0] < 0.55:
        return None, 0, []

    best_score, product = scored[0]
    candidates = []
    seen = set()
    for score, candidate in scored:
        if candidate.id in seen:
            continue
        seen.add(candidate.id)
        candidates.append({
            'id': candidate.id,
            'name': candidate.name,
            'price': str(candidate.price),
            'stock': candidate.stock_quantity,
            'score': round(score, 2),
        })
        if len(candidates) == 3:
            break
    return product, best_score, candidates


def parse_voice_order(transcript, products):
    items = []
    errors = []
    for segment in _segments(transcript):
        quantity, product_text = _quantity_and_product(segment)
        product, score, candidates = _match_product(product_text, products)
        item = {
            'quantity': quantity,
            'spoken_text': product_text,
            'confidence': round(score, 2),
            'candidates': candidates,
        }
        if product is None:
            item['product_id'] = None
            item['product_name'] = product_text
            errors.append(f'Could not identify "{product_text}"')
        else:
            item.update({
                'product_id': product.id,
                'product_name': product.name,
                'price': str(product.price),
                'stock': product.stock_quantity,
            })
        items.append(item)

    return {
        'transcript': transcript,
        'items': items,
        'can_confirm': bool(items) and not errors and all(
            item['confidence'] >= 0.72 for item in items
        ),
        'errors': errors,
    }
