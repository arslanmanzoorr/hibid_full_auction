from flask import Flask, request, jsonify
import requests
from bs4 import BeautifulSoup
import re
import json
from datetime import datetime, timezone

app = Flask(__name__)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}


def extract_auction_id(url):
    """Extract the auction ID from a HiBid catalog URL.

    Supports:
    - https://www.hibid.com/catalog/12345/auction-title
    - https://hibid.com/florida/catalog/12345/auction-title
    - https://subdomain.hibid.com/catalog/12345/auction-title
    - https://www.hibid.com/auction/12345/...
    """
    patterns = [
        r'hibid\.com(?:/[^/]+)?/catalog/(\d+)',
        r'hibid\.com(?:/[^/]+)?/auction/(\d+)',
        r'hibid\.com(?:/[^/]+)?/auctions/(\d+)',
    ]
    for pattern in patterns:
        match = re.search(pattern, url, re.I)
        if match:
            return int(match.group(1))
    return None


def decode_apollo_html_entities(raw):
    """Decode the custom HTML entities HiBid uses in their SSR JSON."""
    return (raw
            .replace('&q;', '"')
            .replace('&l;', '<')
            .replace('&g;', '>')
            .replace('&a;', '&')
            .replace('&s;', "'"))


def extract_apollo_state(html_text):
    """Extract the Apollo state from the SSR HTML page.

    HiBid embeds Apollo cache state in a <script type="application/json">
    tag as part of Angular Universal SSR.
    """
    soup = BeautifulSoup(html_text, 'html.parser')

    for script in soup.find_all('script', type='application/json'):
        if script.string and 'apollo.state' in script.string[:200]:
            decoded = decode_apollo_html_entities(script.string)
            try:
                state = json.loads(decoded)
                return state.get('apollo.state', {})
            except json.JSONDecodeError:
                continue

    # Fallback: try serverApp-state script tag
    state_script = soup.find('script', id='serverApp-state')
    if state_script and state_script.string:
        decoded = decode_apollo_html_entities(state_script.string)
        try:
            state = json.loads(decoded)
            return state.get('apollo.state', {})
        except json.JSONDecodeError:
            pass

    return {}


def resolve_categories(category_refs, apollo_state):
    """Resolve category references from Apollo state."""
    categories = []
    for ref in category_refs:
        if isinstance(ref, dict) and '__ref' in ref:
            cat_key = ref['__ref']
            cat_data = apollo_state.get(cat_key, {})
            name = (cat_data.get('name') or cat_data.get('label')
                    or cat_data.get('description') or cat_data.get('categoryName') or '')
            if name:
                categories.append(name)
    return ' - '.join(categories) if categories else 'Not found'


def find_auction_name(apollo_state, html_text=None):
    """Find the auction event name from Apollo state or page HTML."""
    # Try all Auction entries in Apollo state
    for key, value in apollo_state.items():
        if key.startswith('Auction:') and isinstance(value, dict):
            name = (value.get('eventName') or value.get('name')
                    or value.get('title') or value.get('auctionName'))
            if name:
                return name

    # Fallback: try Auctioneer entries for the company name
    for key, value in apollo_state.items():
        if key.startswith('Auctioneer:') and isinstance(value, dict):
            name = value.get('name') or value.get('companyName')
            if name:
                return name

    # Fallback: extract from page HTML title/meta
    if html_text:
        soup = BeautifulSoup(html_text, 'html.parser')
        og_title = soup.find('meta', property='og:title')
        if og_title:
            return og_title.get('content', '').split('|')[0].strip()
        title_tag = soup.find('title')
        if title_tag:
            return title_tag.get_text().split('|')[0].strip()

    return 'Unknown'


def format_lot_item(lot_data, apollo_state):
    """Format a lot entry from Apollo state into the same format as the single-item scraper."""
    lot_state = lot_data.get('lotState', {})
    featured_pic = lot_data.get('featuredPicture', {}) or {}

    # Collect all image URLs
    all_images = []
    pictures = lot_data.get('pictures', []) or []
    for pic in pictures:
        full_url = pic.get('fullSizeLocation', '')
        thumb_url = pic.get('thumbnailLocation', '')
        hd_thumb = pic.get('hdThumbnailLocation', '')
        if full_url:
            all_images.append(full_url)
        if hd_thumb:
            all_images.append(hd_thumb)
        if thumb_url:
            all_images.append(thumb_url)

    # Add featured picture
    if featured_pic.get('fullSizeLocation'):
        all_images.append(featured_pic['fullSizeLocation'])
    if featured_pic.get('thumbnailLocation'):
        all_images.append(featured_pic['thumbnailLocation'])
    if featured_pic.get('hdThumbnailLocation'):
        all_images.append(featured_pic['hdThumbnailLocation'])

    # Deduplicate
    unique_images = list(dict.fromkeys(all_images))

    # Build gallery
    gallery_images = [pic.get('fullSizeLocation', '') for pic in pictures if pic.get('fullSizeLocation')]
    thumbnail_images = [pic.get('thumbnailLocation', '') for pic in pictures if pic.get('thumbnailLocation')]

    # Resolve category
    category_refs = lot_data.get('category', []) or []
    category = resolve_categories(category_refs, apollo_state)

    # Resolve auction name from lot's auction reference
    auction_ref = lot_data.get('auction', {})
    auction_name = 'Not found'
    if isinstance(auction_ref, dict) and '__ref' in auction_ref:
        auction_data = apollo_state.get(auction_ref['__ref'], {})
        auction_name = (auction_data.get('eventName') or auction_data.get('name')
                        or auction_data.get('title') or 'Not found')

    # Determine expiration status
    is_closed = lot_state.get('isClosed', False)
    status = lot_state.get('status', 'Unknown')
    time_left = lot_state.get('timeLeft', '')

    # Build item name in the format: "Lot # : {number} - {lead}"
    lot_number = lot_data.get('lotNumber', 'Not found')
    lead = lot_data.get('lead', 'Not found')
    item_name = f"Lot # : {lot_number} - {lead}" if lead and lead != 'Not found' else f"Lot # : {lot_number}"

    return {
        'success': True,
        'url': f"https://hibid.com/lot/{lot_data.get('id', '')}",
        'lot_id': lot_data.get('id'),
        'lot_number': str(lot_number),
        'estimate': lot_data.get('estimate', 'Not found') or 'Not found',
        'category': category,
        'item_name': item_name,
        'lead': lead or 'Not found',
        'description': lot_data.get('description', 'Not found') or 'Not found',
        'auction_name': auction_name,
        'is_expired': is_closed,
        'bidding_status': status,
        'time_left': time_left,
        'current_bid': lot_state.get('highBid', 0),
        'min_bid': lot_state.get('minBid', 0),
        'bid_count': lot_state.get('bidCount', 0),
        'quantity': lot_data.get('quantity', 1),
        'shipping_offered': lot_data.get('shippingOffered', False),
        'image_data': {
            'main_image_url': featured_pic.get('fullSizeLocation'),
            'gallery_image_urls': gallery_images,
            'thumbnail_urls': thumbnail_images,
            'all_gallery_images': gallery_images,
            'broad_search_images': []
        },
        'all_unique_image_urls': unique_images,
        'total_unique_images': len(unique_images),
    }


def get_pagination_info(apollo_state):
    """Extract total lot count and page info from the lotSearch query in Apollo state."""
    root_query = apollo_state.get('ROOT_QUERY', {})
    for key, value in root_query.items():
        if 'lotSearch' in key and isinstance(value, dict):
            paged = value.get('pagedResults', {})
            if isinstance(paged, dict):
                return {
                    'total_count': paged.get('totalCount', 0),
                    'page_length': paged.get('pageLength', 100),
                    'page_number': paged.get('pageNumber', 1),
                    'filtered_count': paged.get('filteredCount', 0),
                }
    return None


def scrape_auction_catalog(url, include_expired=False, max_pages=50):
    """Scrape all items from a HiBid auction catalog page.

    Strategy:
    1. Extract auction ID from the URL
    2. Fetch the catalog page HTML (page 1)
    3. Parse the embedded Apollo state (SSR cache)
    4. Extract totalCount to determine number of pages needed
    5. Fetch remaining pages and collect all Lot entries
    6. Filter by lotState.isClosed to remove expired items

    Args:
        url: HiBid catalog URL
        include_expired: If True, include expired/closed lots (default: False)
        max_pages: Maximum number of pages to fetch (default: 50 = up to 5000 lots)
    """
    auction_id = extract_auction_id(url)
    if not auction_id:
        return {
            'success': False,
            'error': 'Could not extract auction ID from URL. Provide a valid HiBid catalog URL (e.g. https://hibid.com/catalog/12345/auction-name).',
            'url': url
        }

    # Build base catalog URL (strip existing query params for clean pagination)
    if 'hibid.com' in url:
        base_url = url.split('?')[0]
    else:
        base_url = f'https://www.hibid.com/catalog/{auction_id}/'

    # ── Page 1 ──────────────────────────────────────────────────────────
    try:
        response = requests.get(base_url, headers=HEADERS, timeout=30)
        response.raise_for_status()
    except requests.RequestException as e:
        return {
            'success': False,
            'error': f'Failed to fetch catalog page: {str(e)}',
            'url': base_url
        }

    apollo_state = extract_apollo_state(response.text)
    if not apollo_state:
        return {
            'success': False,
            'error': 'Could not extract auction data from the page. The auction may not exist or the page format has changed.',
            'url': base_url,
            'auction_id': auction_id
        }

    # Check if auction exists
    root_query = apollo_state.get('ROOT_QUERY', {})
    auction_key = None
    for key in root_query:
        if 'auction' in key.lower() and str(auction_id) in key:
            auction_key = key
            break

    if auction_key and root_query.get(auction_key) is None:
        return {
            'success': False,
            'error': 'This auction does not exist or has been removed from HiBid.',
            'url': base_url,
            'auction_id': auction_id
        }

    # Get auction name early (from page 1 data)
    auction_name = find_auction_name(apollo_state, response.text)

    # Extract lots from page 1
    all_lot_entries = {}
    for key, value in apollo_state.items():
        if key.startswith('Lot:') and isinstance(value, dict):
            all_lot_entries[key] = value

    if not all_lot_entries:
        return {
            'success': False,
            'error': 'No lots found in this auction catalog. The auction may have no items listed.',
            'url': base_url,
            'auction_id': auction_id
        }

    # ── Pagination ──────────────────────────────────────────────────────
    pagination = get_pagination_info(apollo_state)
    total_count = pagination['total_count'] if pagination else len(all_lot_entries)
    page_length = pagination['page_length'] if pagination else 100
    total_pages = -(-total_count // page_length)  # Ceiling division
    total_pages = min(total_pages, max_pages)

    pages_fetched = 1
    if total_pages > 1:
        for page_num in range(2, total_pages + 1):
            try:
                page_url = f"{base_url}?apage={page_num}"
                page_response = requests.get(page_url, headers=HEADERS, timeout=30)
                if page_response.status_code != 200:
                    break

                page_apollo = extract_apollo_state(page_response.text)
                if not page_apollo:
                    break

                page_lots = {k: v for k, v in page_apollo.items()
                             if k.startswith('Lot:') and isinstance(v, dict)}

                if not page_lots:
                    break

                # Check for duplicate lots (stop if we see all same IDs)
                new_keys = set(page_lots.keys()) - set(all_lot_entries.keys())
                if not new_keys:
                    break  # All duplicates — we've gone past the end

                all_lot_entries.update(page_lots)
                pages_fetched += 1

            except requests.RequestException:
                break

    # ── Format and filter ───────────────────────────────────────────────
    all_items = []
    for lot_key, lot_data in all_lot_entries.items():
        item = format_lot_item(lot_data, apollo_state)
        all_items.append(item)

    if not include_expired:
        active_items = [item for item in all_items if not item.get('is_expired', False)]
    else:
        active_items = all_items

    expired_count = sum(1 for item in all_items if item.get('is_expired', False))

    # Sort by lot number
    def sort_key(item):
        lot_num = item.get('lot_number', '0')
        try:
            return int(re.sub(r'[^\d]', '', str(lot_num)) or '0')
        except (ValueError, TypeError):
            return 0

    active_items.sort(key=sort_key)

    # Fallback auction name from lot items
    if auction_name == 'Unknown':
        for item in all_items:
            if item.get('auction_name') and item['auction_name'] != 'Not found':
                auction_name = item['auction_name']
                break

    return {
        'success': True,
        'url': base_url,
        'auction_id': auction_id,
        'auction_name': auction_name,
        'total_lots_in_auction': total_count,
        'total_lots_scraped': len(all_items),
        'active_items_count': len(active_items),
        'expired_items_filtered': expired_count,
        'pages_fetched': pages_fetched,
        'items': active_items,
        'scraped_at': datetime.now(timezone.utc).isoformat()
    }


# ── Single Lot Scraper (identical to the original scraper) ─────────────────

def scrape_single_lot(url):
    """Scrape a single lot detail page using BeautifulSoup (same as original scraper)."""
    try:
        response = requests.get(url, headers=HEADERS, timeout=30)
        response.raise_for_status()
    except requests.RequestException as e:
        return {'error': f'Failed to fetch URL: {str(e)}', 'url': url}

    soup = BeautifulSoup(response.text, 'html.parser')

    result_data = {
        'success': True,
        'url': url,
        'lot_number': "Not found",
        'estimate': "Not found",
        'category': "Not found",
        'item_name': "Not found",
        'lead': "Not found",
        'description': "Not found",
        'auction_name': "Not found",
        'image_data': {
            'main_image_url': None,
            'gallery_image_urls': [],
            'thumbnail_urls': [],
            'all_gallery_images': [],
            'broad_search_images': []
        },
        'all_unique_image_urls': [],
        'total_unique_images': 0
    }

    # Extract auction name
    try:
        auction_elem = soup.find('th', string=re.compile(r'Name', re.I))
        if auction_elem and auction_elem.find_next_sibling('td'):
            result_data['auction_name'] = auction_elem.find_next_sibling('td').get_text(strip=True)
    except Exception:
        pass

    # Extract lot number
    try:
        lot_elem = soup.find('th', string=re.compile(r'Lot #', re.I))
        if lot_elem and lot_elem.find_next_sibling('td'):
            result_data['lot_number'] = lot_elem.find_next_sibling('td').get_text(strip=True)
    except Exception:
        pass

    # Extract estimate
    try:
        estimate_elem = soup.find('th', string=re.compile(r'Estimate', re.I))
        if estimate_elem and estimate_elem.find_next_sibling('td'):
            result_data['estimate'] = estimate_elem.find_next_sibling('td').get_text(strip=True)
    except Exception:
        pass

    # Extract category
    try:
        category_elem = soup.find('th', string=re.compile(r'Group.*Category', re.I))
        if category_elem and category_elem.find_next_sibling('td'):
            result_data['category'] = category_elem.find_next_sibling('td').get_text(strip=True)
    except Exception:
        pass

    # Extract item name from heading
    try:
        heading_elem = soup.find('h1')
        if heading_elem:
            heading_text = heading_elem.get_text(strip=True)
            if re.search(r'Lot\s*#\s*:\s*\d+', heading_text):
                result_data['item_name'] = heading_text
            else:
                item_elem = soup.find('th', string=re.compile(r'Item Name', re.I))
                if item_elem and item_elem.find_next_sibling('td'):
                    result_data['item_name'] = item_elem.find_next_sibling('td').get_text(strip=True)
        else:
            item_elem = soup.find('th', string=re.compile(r'Item Name', re.I))
            if item_elem and item_elem.find_next_sibling('td'):
                result_data['item_name'] = item_elem.find_next_sibling('td').get_text(strip=True)
    except Exception:
        pass

    # Extract lead
    try:
        lead_elem = soup.find('th', string=re.compile(r'Lead', re.I))
        if lead_elem and lead_elem.find_next_sibling('td'):
            result_data['lead'] = lead_elem.find_next_sibling('td').get_text(strip=True)
    except Exception:
        pass

    # Extract description
    try:
        desc_elem = soup.find('th', string=re.compile(r'Description', re.I))
        if desc_elem and desc_elem.find_next_sibling('td'):
            result_data['description'] = desc_elem.find_next_sibling('td').get_text(strip=True)
    except Exception:
        pass

    # Extract images
    all_images = []

    for img in soup.find_all('img'):
        src = img.get('src')
        if src:
            if src.startswith('//'):
                src = 'https:' + src
            elif src.startswith('/'):
                src = 'https://hibid.com' + src
            all_images.append(src)

    for element in soup.find_all(attrs={'style': True}):
        style = element.get('style', '')
        if 'background-image:' in style and 'hibid.com' in style:
            url_match = re.search(r"url\('([^']+)'\)", style)
            if url_match:
                img_url = url_match.group(1)
                img_url = img_url.replace("&amp;", "&")
                if img_url.startswith('//'):
                    img_url = 'https:' + img_url
                elif img_url.startswith('/'):
                    img_url = 'https://hibid.com' + img_url
                all_images.append(img_url)

    unique_images = list(set(all_images))
    filtered_images = [
        img for img in unique_images
        if not any(exclude in img.lower() for exclude in ["logo", "bbb", "privacy", "favicon", "icon"])
    ]

    result_data['all_unique_image_urls'] = filtered_images
    result_data['total_unique_images'] = len(filtered_images)
    result_data['image_data']['gallery_image_urls'] = filtered_images[:10]

    return result_data


# ── API Endpoints ──────────────────────────────────────────────────────────

@app.route('/scrape-auction', methods=['POST'])
def scrape_auction():
    """Scrape all active items from an auction catalog.

    Request body:
    {
        "url": "https://www.hibid.com/catalog/12345/auction-title",
        "include_expired": false,  // optional, default: false
        "max_pages": 50            // optional, default: 50 (up to 5000 lots)
    }
    """
    try:
        data = request.json
        if not data or 'url' not in data:
            return jsonify({'error': 'URL is required in request body'}), 400

        url = data['url']
        include_expired = data.get('include_expired', False)
        max_pages = data.get('max_pages', 50)

        result = scrape_auction_catalog(url, include_expired=include_expired, max_pages=max_pages)

        if not result.get('success', False):
            return jsonify(result), 500

        return jsonify(result)

    except Exception as e:
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/extract-all', methods=['POST'])
def extract_single_lot():
    """Extract data from a single lot detail page (backward compatible).

    Request body:
    {
        "url": "https://www.hibid.com/lot/12345/1"
    }
    """
    try:
        data = request.json
        if not data or 'url' not in data:
            return jsonify({'error': 'URL is required in request body'}), 400

        url = data['url']
        result = scrape_single_lot(url)

        if 'error' in result and not result.get('success', False):
            return jsonify(result), 500

        return jsonify(result)

    except Exception as e:
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@app.route('/health', methods=['GET'])
def health_check():
    """Health check endpoint."""
    return jsonify({
        'status': 'ok',
        'message': 'HiBid Auction Catalog Scraper API is running',
        'version': '1.0'
    })


@app.route('/', methods=['GET'])
def api_info():
    """API information endpoint."""
    return jsonify({
        'name': 'HiBid Auction Catalog Scraper API',
        'version': '1.0',
        'description': 'Scrape all items from a HiBid auction catalog. Filters out expired items by default.',
        'endpoints': {
            '/scrape-auction': {
                'method': 'POST',
                'description': 'Scrape all active items from an auction catalog page',
                'body': {
                    'url': 'HiBid catalog URL (required)',
                    'include_expired': 'Include expired/closed items (optional, default: false)',
                }
            },
            '/extract-all': {
                'method': 'POST',
                'description': 'Extract data from a single lot detail page',
                'body': {'url': 'lot_detail_page_url'}
            },
            '/health': {
                'method': 'GET',
                'description': 'Health check endpoint'
            }
        }
    })


# For Vercel deployment - export the Flask app directly

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=8001)
