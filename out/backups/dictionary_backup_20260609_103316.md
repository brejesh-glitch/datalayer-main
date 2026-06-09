# Data Dictionary

## customers

| Column | Semantic type | Conf. | PII | Status | Sign-off |
|---|---|---:|---|---|---|
| city | city | 0.60 | low | unverified | pending |
| country | country | 0.60 | none | unverified | pending |
| customer_id | identifier | 0.75 | none | unverified | not_required |
| email | email | 0.99 | high | auto_confirmed | pending |
| first_name | free_text | 0.30 | unknown | unverified | pending |
| last_name | free_text | 0.30 | unknown | unverified | pending |
| phone | phone | 0.99 | high | auto_confirmed | pending |

## dealerships

| Column | Semantic type | Conf. | PII | Status | Sign-off |
|---|---|---:|---|---|---|
| city | city | 0.60 | low | unverified | pending |
| country | country | 0.60 | none | unverified | pending |
| dealer_id | identifier | 0.75 | none | unverified | not_required |
| dealer_name | free_text | 0.30 | unknown | unverified | pending |
| email | email | 0.99 | high | auto_confirmed | pending |
| phone | phone | 0.99 | high | auto_confirmed | pending |

## insurance

| Column | Semantic type | Conf. | PII | Status | Sign-off |
|---|---|---:|---|---|---|
| customer_id | foreign_key → insurance.vehicle_id | 0.99 | none | auto_confirmed | not_required |
| policy_id | identifier | 0.75 | none | unverified | not_required |
| policy_status | status_enum | 0.65 | none | unverified | pending |
| premium_amount | currency_amount | 0.65 | none | unverified | pending |
| provider_name | display_name | 0.65 | none | unverified | pending |
| start_date | date | 0.99 | none | auto_confirmed | not_required |
| vehicle_id | foreign_key → insurance.customer_id | 0.99 | none | auto_confirmed | not_required |

## maintenance

| Column | Semantic type | Conf. | PII | Status | Sign-off |
|---|---|---:|---|---|---|
| cost | currency_amount | 0.60 | none | unverified | pending |
| dealer_id | foreign_key → dealerships.dealer_id | 0.99 | none | auto_confirmed | not_required |
| description | free_text | 0.30 | unknown | unverified | pending |
| maintenance_id | identifier | 0.75 | none | unverified | not_required |
| service_date | date | 0.99 | none | auto_confirmed | not_required |
| vin | foreign_key → vehicles.vin | 0.99 | none | auto_confirmed | not_required |

## sales

| Column | Semantic type | Conf. | PII | Status | Sign-off |
|---|---|---:|---|---|---|
| customer_id | foreign_key → customers.customer_id | 0.99 | none | auto_confirmed | not_required |
| dealer_id | foreign_key → dealerships.dealer_id | 0.99 | none | auto_confirmed | not_required |
| sale_date | date | 0.99 | none | auto_confirmed | not_required |
| sale_id | identifier | 0.75 | none | unverified | not_required |
| sale_price | currency_amount | 0.60 | none | unverified | pending |
| vin | foreign_key → vehicles.vin | 0.99 | none | auto_confirmed | not_required |

## vehicles

| Column | Semantic type | Conf. | PII | Status | Sign-off |
|---|---|---:|---|---|---|
| color | free_text | 0.30 | unknown | unverified | pending |
| is_electric | boolean_flag | 0.82 | none | unverified | not_required |
| make | free_text | 0.30 | unknown | unverified | pending |
| model | free_text | 0.30 | unknown | unverified | pending |
| price | currency_amount | 0.60 | none | unverified | pending |
| vin | free_text | 0.30 | unknown | unverified | pending |
| year | numeric_measure | 0.30 | unknown | unverified | pending |
