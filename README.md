# HiBid Auction Catalog Scraper

Scrapes **all items** from a HiBid auction catalog page and returns data in the same format as the single-item scraper.

## Features

- Scrape all active lots from an auction catalog
- Filters out expired/closed items by default (can be toggled)
- Same data format per item as the single-item scraper
- Concurrent scraping with configurable workers
- Vercel-deployable (Flask + requests + BeautifulSoup only)
- Also includes single-item extraction endpoint for backward compatibility

## Endpoints

### `POST /scrape-auction`
Scrape all items from an auction catalog.

**Request Body:**
```json
{
    "url": "https://www.hibid.com/catalog/12345/auction-title",
    "include_expired": false,
    "max_workers": 5
}
```

**Response:**
```json
{
    "success": true,
    "auction_id": "12345",
    "total_lots_found": 50,
    "active_items_count": 42,
    "expired_items_filtered": 8,
    "items": [
        {
            "lot_number": "1",
            "item_name": "Lot # : 1 - Example Item",
            "estimate": "$10 - $20",
            "category": "Jewelry",
            "lead": "...",
            "description": "...",
            "current_bid": "$15.00",
            "is_expired": false,
            "bidding_status": "Active",
            "all_unique_image_urls": ["..."],
            "total_unique_images": 3
        }
    ]
}
```

### `POST /extract-all`
Extract data from a **single** lot detail page.

**Request Body:**
```json
{
    "url": "https://www.hibid.com/lot/12345-001/lot-title"
}
```

### `GET /health`
Health check endpoint.

### `GET /`
API info with endpoint documentation.

## Deployment

### Local
```bash
pip install -r requirements.txt
python app.py
```

### Vercel
```bash
vercel deploy
```

## Future Merging

This scraper is designed to be easily merged with the single-item scraper:
- Same data format per item
- Same dependencies
- Shared extraction logic in `scrape_single_lot()`
