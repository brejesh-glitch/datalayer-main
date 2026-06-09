"""Generate a complex and cryptic CSV dataset for testing the LLM brain fallback.

This script creates data/obscure_billing.csv containing:
1. Alphanumeric IDs that don't match typical 'id' name suffixes.
2. Coordinate strings (no heuristic rules/patterns exist for this).
3. International phone numbers (bypasses US phone regex).
4. Raw financial decimals without standard naming (e.g. amount, price, cost).
5. Tax identification numbers (EIN-like structures).
6. Non-ISO dates (DD/MM/YYYY format) with obscure headers.
7. Category tiers with custom naming.
8. Domain names.
9. Non-UUID entity references.
"""

import csv
from pathlib import Path
import random

def generate_data():
    out_dir = Path("data")
    out_dir.mkdir(exist_ok=True)
    out_file = out_dir / "obscure_billing.csv"
    
    # Define realistic but structurally obscure records
    headers = [
        "entry_key",
        "inbox_addr",
        "loc_coordinates",
        "dial_code",
        "gross_val",
        "biz_identifier",
        "acquired_on",
        "subscription_tier",
        "client_host",
        "user_ref_key"
    ]
    
    tiers = ["starter_pkg", "professional_pkg", "enterprise_pkg", "custom_pkg"]
    domains = ["internal.corp", "prod-api.io", "staging.dev", "billing.net"]
    
    rows = []
    
    # Base coordinate, phone, and date formats
    for i in range(100):
        # 1. entry_key (Alphanumeric transaction key)
        entry_key = f"TXN_{20000 + i:05d}_{random.choice(['X', 'Y', 'Z'])}"
        
        # 2. inbox_addr (Electronic mail)
        inbox_addr = f"entity_{100 + i}@subdomain.{random.choice(domains)}"
        
        # 3. loc_coordinates (Latitude, Longitude)
        lat = round(37.0 + random.uniform(-1.0, 1.0), 4)
        lon = round(-122.0 + random.uniform(-1.0, 1.0), 4)
        loc_coordinates = f"{lat},{lon}"
        
        # 4. dial_code (International phone numbers)
        dial_code = f"+44 20 {random.randint(7000, 9999)} {random.randint(1000, 9999)}"
        
        # 5. gross_val (Currency amounts)
        gross_val = round(499.0 + random.uniform(10.0, 5000.0), 2)
        
        # 6. biz_identifier (EIN / Employer Tax ID: XX-XXXXXXX)
        biz_identifier = f"{random.randint(10, 99)}-{random.randint(1000000, 9999999)}"
        
        # 7. acquired_on (Non-ISO dates: DD/MM/YYYY)
        day = f"{random.randint(1, 28):02d}"
        month = f"{random.randint(1, 12):02d}"
        year = f"202{random.randint(4, 6)}"
        acquired_on = f"{day}/{month}/{year}"
        
        # 8. subscription_tier (Categorical enum)
        subscription_tier = tiers[i % len(tiers)]
        
        # 9. client_host (Hostname / domain)
        client_host = f"node-{i:03d}.{random.choice(domains)}"
        
        # 10. user_ref_key (Non-UUID user references)
        user_ref_key = f"usr_{50000 + (i % 25)}"
        
        rows.append([
            entry_key,
            inbox_addr,
            loc_coordinates,
            dial_code,
            gross_val,
            biz_identifier,
            acquired_on,
            subscription_tier,
            client_host,
            user_ref_key
        ])
        
    with open(out_file, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(rows)
        
    print(f"Generated {len(rows)} rows of complex/cryptic data in {out_file}")

if __name__ == "__main__":
    generate_data()
