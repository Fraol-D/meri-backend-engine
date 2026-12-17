# API Contract

## 1. Purpose

This document defines the API contract between the frontend, voice service (Voxide), and backend for the MVP.

The purpose is to ensure that all services agree on:

* what data is sent
* what data is returned
* which service owns each responsibility
* how business operations are represented
* how errors and ambiguous requests are handled

The API should remain small and focused on the MVP.

---

## 2. Service Responsibilities

### Frontend

Responsible for:

* User interface
* Text input
* Displaying responses
* Language selection
* Voice interaction UI
* Sending requests to the appropriate service

The frontend does not own business data or business rules.

### Voxide Service

Responsible for:

* Voice input
* Speech-to-text
* Voice output / text-to-speech
* Voice interaction flow
* Passing normalized user requests to the backend
* Returning backend responses through voice when appropriate

Voxide should not be the source of truth for business data.

### Backend

Responsible for:

* Request validation
* Interpreting/normalizing user intent
* Business operations
* Business rules
* Database access
* Persisting business data
* Retrieving business data
* Deterministic calculations
* Returning structured results

The backend/database is the source of truth for business state.

---

# 3. API Base

All backend API endpoints should use a versioned prefix:

`/api/v1`

The exact production domain is deployment-dependent.

---

# 4. Core API Operations

The MVP supports these core operations:

1. Record a business event (`POST /api/v1/events`)
2. List, inspect, edit, and soft-delete recorded events (`GET /api/v1/events`, `GET /api/v1/events/{event_id}`, `PATCH /api/v1/events/{event_id}`, `DELETE /api/v1/events/{event_id}`)
3. Query business information (`POST /api/v1/query`)
4. Dashboard summary (`GET /api/v1/dashboard`)
5. Health check (`GET /api/v1/health`)

The API should support natural-language interaction while keeping the resulting business operations structured and deterministic.

---

# 5. Record Business Event

## Endpoint

`POST /api/v1/events`

Optional query parameter:

* `allow_oversell` (boolean, default `false`): when `true`, bypasses the overselling stock guard for `sale` events. Never stored in `data`.

## Purpose

Records a business event after the user's natural-language request has been interpreted and validated.

Supported MVP event types:

* `sale`
* `expense`
* `purchase`
* `inventory_adjustment`
* `customer_debt`
* `debt_payment`

The API should be designed so additional event types can be added later without redesigning the entire system.

---

## Request

```json
{
  "business_id": "business_123",
  "language": "en",
  "event_type": "sale",
  "data": {
    "item": "shirts",
    "quantity": 3,
    "amount": 900,
    "currency": "ETB",
    "customer": null,
    "date": "2026-09-17"
  }
}
```

### Required fields

| Field         | Type   | Description                       |
| ------------- | ------ | --------------------------------- |
| `business_id` | string | Identifies the business           |
| `language`    | string | Language used for the interaction |
| `event_type`  | string | Type of business event            |
| `data`        | object | Structured event information      |

The exact identity/authentication mechanism for `business_id` is an MVP implementation decision and must not be assumed to represent a full authentication system.

---

# 6. Event Data

## Sale

Example:

```json
{
  "event_type": "sale",
  "data": {
    "item": "shirts",
    "quantity": 3,
    "amount": 900,
    "currency": "ETB",
    "customer": null,
    "date": "2026-09-17"
  }
}
```

Possible fields:

* `item` (required)
* `quantity` (required, > 0)
* `amount` (required, > 0 — total sale value after discounts)
* `currency` (optional, default `ETB`)
* `customer` (optional; required when `paid_amount` leaves an unpaid balance)
* `date` (optional, ISO `YYYY-MM-DD`, defaults to business today)
* `unit` (optional, string or null)
* `paid_amount` (optional, number with `0 <= paid_amount <= amount`; absent or `null` means fully paid)

Credit/partial-payment rules for `sale`:

* `unpaid = amount - paid_amount` (when `paid_amount` is present and not `null`; otherwise `0`).
* Negative `paid_amount` or `paid_amount > amount` returns `400 VALIDATION_ERROR`.
* If `unpaid > 0` and `customer` is missing/blank, the backend returns `400 NEEDS_CLARIFICATION` with `missing_fields: ["customer"]` and message `"Who owes the remaining {unpaid} {currency}?"`.
* Stock decreases by `quantity` exactly like any sale, and sales totals continue to count the full `amount`.
* Success/update messages include the remaining balance owed when `unpaid > 0` (e.g. `"Sale recorded successfully: 2 shirts for 1000 ETB. Abebe owes 400 ETB."`).

---

## Expense

Example:

```json
{
  "event_type": "expense",
  "data": {
    "description": "transportation",
    "amount": 2000,
    "currency": "ETB",
    "category": "transportation",
    "date": "2026-09-17"
  }
}
```

Possible fields:

* `description`
* `amount`
* `currency`
* `category`
* `date`

---

## Purchase

Example:

```json
{
  "event_type": "purchase",
  "data": {
    "item": "shirts",
    "quantity": 20,
    "amount": 8000,
    "currency": "ETB",
    "supplier": null,
    "date": "2026-09-17"
  }
}
```

Possible fields:

* `item`
* `quantity`
* `amount`
* `currency`
* `supplier`
* `date`

---

## Inventory Adjustment

Example:

```json
{
  "event_type": "inventory_adjustment",
  "data": {
    "item": "shirts",
    "quantity": -2,
    "reason": "damaged",
    "date": "2026-09-17"
  }
}
```

A positive quantity increases inventory.

A negative quantity decreases inventory.

---

## Customer Debt

Example:

```json
{
  "event_type": "customer_debt",
  "data": {
    "customer": "Hana",
    "amount": 600,
    "currency": "ETB",
    "direction": "owed_to_business",
    "date": "2026-09-17"
  }
}
```

Possible fields:

* `customer`
* `amount`
* `currency`
* `direction`
* `date`

---

## Debt Payment

Records a customer paying back money they owe the business.

Example:

```json
{
  "event_type": "debt_payment",
  "data": {
    "customer": "Abebe",
    "amount": 400,
    "currency": "ETB",
    "date": "2026-09-17",
    "note": "for shirts"
  }
}
```

Possible fields:

* `customer` (required, non-empty string)
* `amount` (required, > 0)
* `currency` (optional, default `ETB`)
* `date` (optional, ISO `YYYY-MM-DD`, defaults to business today)
* `note` (optional, string or null)

Overpayment is allowed (a customer's balance may drop below zero; the dashboard only lists positive balances).

### Customer Debt Balance Formula

Across `GET /api/v1/dashboard` (`customer_debt`) and `POST /api/v1/query` debt queries, each customer's balance is computed dynamically per normalized customer name and currency over active (non soft-deleted) events:

```text
balance = sum(customer_debt where direction == "owed_to_business")
        - sum(customer_debt where direction == "owed_by_business")
        + sum(sale unpaid portions where paid_amount < amount)
        - sum(debt_payment amounts)
```

Because balances are derived from active events, editing or soft-deleting any contributing event recalculates the balance immediately.

---

## Stock Guard (Overselling)

Current stock for an item is computed over active events using the same item-name normalization as the dashboard inventory (`purchases + inventory_adjustments - sales`). An item is **tracked** if it has at least one active `purchase` or `inventory_adjustment` event; untracked items are never blocked.

When `POST /api/v1/events` creates a `sale`, or `PATCH /api/v1/events/{event_id}` updates a `sale` in a way that can reduce stock further (quantity increases or normalized item name changes, excluding the event being edited from available stock), and `quantity > available` for a tracked item (unless `allow_oversell=true` is passed as a query parameter), the backend rejects the request with `409 Conflict` and saves nothing. Editing only non-stock fields (such as price, amount, `paid_amount`, customer, date, or note) or reducing quantity on a `sale` never triggers `409`, even when stock is already negative:

```json
{
  "success": false,
  "error": {
    "code": "INSUFFICIENT_STOCK",
    "message": "Only 5 shirts in stock, but this sale is for 10.",
    "details": {
      "item": "shirts",
      "available": 5,
      "requested": 10,
      "unit": null
    }
  }
}
```

When `available <= 0`, `error.message` is `"No <item> left in stock, but this sale is for <requested>."` while `error.details.available` preserves the true computed number (which may be `0` or negative).

Purchases, expenses, customer debts, and debt payments are unaffected. An idempotent replay (`Idempotency-Key`) of an already-saved sale returns the saved event (`201`) without triggering a `409`.

---

# 7. Event Response

## Success

`201 Created`

```json
{
  "success": true,
  "event": {
    "id": "event_123",
    "event_type": "sale",
    "data": {
      "item": "shirts",
      "quantity": 3,
      "amount": 900,
      "currency": "ETB",
      "date": "2026-09-17"
    }
  },
  "message": "Sale recorded successfully."
}
```

The backend response should contain enough structured information for the frontend or Voxide service to generate an appropriate user-facing response.

---

# 8. Ambiguous or Incomplete Requests

The system must not silently create incorrect business records.

If required information is missing or ambiguous, the backend should return a clarification response instead of creating the event.

Example:

```json
{
  "success": false,
  "status": "needs_clarification",
  "message": "What amount was the sale?",
  "missing_fields": [
    "amount"
  ]
}
```

The frontend/Voxide service can then ask the user for the missing information.

---

# 8a. Manage Recorded Events (List, Get, Edit, Soft Delete)

All event-management endpoints require Bearer authentication (`Authorization: Bearer <token>`). The business identity (`business_id = biz_<sub>`) is always derived from the verified JWT; any `business_id` query or body parameter sent by the client is ignored. Another business's event ID always returns `404 NOT_FOUND`.

## `EventRecord` Shape

```json
{
  "id": "event_123",
  "event_type": "sale",
  "language": "en",
  "data": {
    "item": "Shoes",
    "quantity": 5,
    "amount": 30000,
    "currency": "ETB",
    "customer": null,
    "date": "2026-09-17"
  },
  "created_at": "2026-09-17T10:00:00+00:00",
  "updated_at": null
}
```

## List Events

`GET /api/v1/events?types=sale,purchase&start=YYYY-MM-DD&end=YYYY-MM-DD&limit=20&offset=0`

Query parameters:

* `types` (optional): comma-separated subset of `sale`, `purchase`, `expense`, `customer_debt`, `debt_payment`, `inventory_adjustment` (unknown type returns `400 VALIDATION_ERROR`).
* `start`, `end` (optional): inclusive ISO business dates (`YYYY-MM-DD`) matched against `data.date` (invalid date or `start > end` returns `400 VALIDATION_ERROR`).
* `limit` (optional): default `20`, min `1`, max `100` (out of range returns `400 VALIDATION_ERROR`).
* `offset` (optional): default `0`, min `0`.

Soft-deleted events are excluded. Results are ordered by `data.date` descending, then `created_at` descending, then `id` ascending.

Response (`200 OK`):

```json
{
  "success": true,
  "items": [ /* EventRecord[] */ ],
  "total": 1,
  "limit": 20,
  "offset": 0
}
```

## Get Event

`GET /api/v1/events/{event_id}`

Response (`200 OK`):

```json
{
  "success": true,
  "event": { /* EventRecord */ }
}
```

Returns `404 NOT_FOUND` if the event does not exist, belongs to another business, or is soft-deleted.

## Edit Event

`PATCH /api/v1/events/{event_id}` (optional query parameter `allow_oversell=true`)

Replaces the event's `data` payload in full (`event_type` cannot be changed). The new `data` is validated using the same per-type handler as `POST /api/v1/events` (required fields, Decimal money/bounds checks, currency/date normalization, unit-word guard computed excluding the event being edited, and for `sale` events the overselling stock guard computed excluding the event being edited unless `allow_oversell=true`). Updates `updated_at`.

Request:

```json
{
  "data": {
    "item": "Shoes",
    "quantity": 5,
    "amount": 30000,
    "currency": "ETB",
    "date": "2026-09-17"
  }
}
```

Response (`200 OK`):

```json
{
  "success": true,
  "event": { /* updated EventRecord with updated_at set */ },
  "message": "Sale updated: 5 Shoes for 30000 ETB."
}
```

Returns `404 NOT_FOUND` if nonexistent, owned by another business, or soft-deleted; `400` (`VALIDATION_ERROR` or `NEEDS_CLARIFICATION`) on invalid data; `409 INSUFFICIENT_STOCK` if updating a `sale` increases quantity or changes the normalized item name such that it exceeds available stock of a tracked item without `allow_oversell=true`; `500 PERSISTENCE_ERROR` if the transaction commit fails.

## Soft-Delete Event

`DELETE /api/v1/events/{event_id}`

Marks the event soft-deleted (`deleted_at` set). Soft-deleted events are excluded from `GET /api/v1/events`, `GET /api/v1/events/{event_id}`, `PATCH /api/v1/events/{event_id}`, `GET /api/v1/dashboard`, `POST /api/v1/query`, and unit-word stock checks.

Response (`200 OK`):

```json
{
  "success": true,
  "event_id": "event_123",
  "deleted_at": "2026-09-17T10:05:00+00:00",
  "message": "Record deleted."
}
```

Deleting an already-deleted event belonging to the same business is idempotent and returns `200 OK` with the original `deleted_at`. Nonexistent IDs and other businesses' events return `404 NOT_FOUND`.

## Idempotency-Key Interplay with Soft Deletes

If a `POST /api/v1/events` request replays an `Idempotency-Key` whose previously created event was later soft-deleted, the backend does **not** resurrect the deleted event and returns `409 Conflict` with error code `IDEMPOTENCY_CONFLICT` (`"Idempotency-Key refers to a deleted event."`).

## 404 Error Body

```json
{
  "success": false,
  "error": {
    "code": "NOT_FOUND",
    "message": "Record not found."
  }
}
```

---

# 9. Query Business Information

## Endpoint

`POST /api/v1/query`

## Purpose

Allows the user to ask questions about their stored business information using natural language.

Examples:

* "How much did I sell today?"
* "What did I spend this week?"
* "How many shirts do I have left?"
* "Who owes me money?"
* "How much does Hana owe me?"
* "What were my biggest expenses this month?"

---

## Request

```json
{
  "business_id": "business_123",
  "language": "en",
  "query": "How much did I sell today?"
}
```

---

## Response

Example:

```json
{
  "success": true,
  "query_type": "sales_total",
  "result": {
    "amount": 4500,
    "currency": "ETB",
    "period": {
      "start": "2026-09-17",
      "end": "2026-09-17"
    }
  },
  "message": "You sold 4,500 ETB today."
}
```

The `result` should contain structured data whenever possible.

The `message` is the user-facing representation of the verified result.

---

# 10. Query Types

The MVP should support a limited set of deterministic query types.

Examples:

### Sales

* total sales
* sales for a period
* sales of a specific item

### Expenses

* total expenses
* expenses for a period
* expenses by category

### Purchases

* purchase history
* total purchases
* purchases of a specific item

### Inventory

* current quantity
* inventory changes

### Customer Debt

* customers who owe money
* amount owed by a specific customer
* total outstanding debt

Balances combine `customer_debt` entries, unpaid portions of credit `sale` events (`amount - paid_amount`), and `debt_payment` repayments across active events.

The exact query parser/LLM implementation is an implementation detail. The final result must come from the database and business logic rather than from an LLM's unsupported assumptions.

---

# 11. Health Check

## Endpoint

`GET /api/v1/health`

## Response

```json
{
  "status": "ok"
}
```

Used by the frontend, deployment platform, and team during integration/testing.

---

# 12. Error Format

Errors should use a consistent structure.

Example:

```json
{
  "success": false,
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Amount must be greater than zero."
  }
}
```

Errors may optionally include an `error.details` object with machine-readable context (for example, `INSUFFICIENT_STOCK` includes `item`, `available`, `requested`, and `unit`).

Suggested error codes:

* `VALIDATION_ERROR`
* `NOT_FOUND`
* `INSUFFICIENT_STOCK`
* `IDEMPOTENCY_CONFLICT`
* `INVALID_REQUEST`
* `NEEDS_CLARIFICATION`
* `INTERNAL_ERROR`

---

# 13. Natural Language Flow

The API is designed around the following flow:

```text
User speaks/types
        ↓
Voice service converts speech to text
        ↓
Natural-language request
        ↓
Backend interprets request
        ↓
Structured intent/data
        ↓
Validation
        ↓
Business logic
        ↓
Database
        ↓
Verified result
        ↓
Response
        ↓
Text and/or voice output
```

The LLM may assist with interpretation and response generation, but it must not become the source of truth for business state.

---

# 14. Multilingual Flow

Language should be treated as an interaction property rather than a business-logic dependency.

```text
Amharic / Oromo / English / other supported language
                    ↓
             User request
                    ↓
        Intent + structured data
                    ↓
       Language-independent logic
                    ↓
               Database
                    ↓
          Verified structured result
                    ↓
       Response in requested language
```

This allows additional languages to be added without rewriting the business logic.

---

# 15. Voice Integration

Voxide is responsible for voice-specific processing.

The backend should receive normalized information rather than depending on a particular voice provider's internal format.

For example, the backend should ultimately receive a request equivalent to:

```json
{
  "business_id": "business_123",
  "language": "en",
  "query": "How much did I sell today?"
}
```

rather than being tightly coupled to Voxide-specific audio-processing details.

The exact Voxide integration contract should be finalized by the person implementing the Voxide service.

---

# 16. Advice

The MVP may support basic business advice based only on information already stored in the database.

Example:

```text
User:
"Should I buy more stock?"

Backend:
- retrieves relevant inventory/sales data
- calculates relevant metrics
- produces a response based on available business data
```

External research and Scholarxiv integration are **not part of the MVP API**.

When Scholarxiv is added after the MVP, it should be integrated as an additional information/research capability rather than changing the core business-data API.

---

# 17. Source of Truth

The database is the source of truth for business state.

The following must not be treated as authoritative:

* LLM memory
* frontend state
* Voxide state
* generated text

For example:

```text
User:
"I sold three shirts for 900 ETB."

        ↓

LLM extracts:
sale
quantity = 3
amount = 900
item = shirts

        ↓

Backend validates

        ↓

Database records the sale

        ↓

Future query reads from database
```

---

# 18. MVP Non-Goals

The API does not need to support:

* full accounting
* advanced forecasting
* complex analytics
* external research retrieval
* Scholarxiv integration
* sophisticated recommendation systems
* large-scale automation
* every possible business operation

The contract should remain small enough for the team to implement within the hackathon.

---

# 19. Integration Rule

All three services must implement against this contract.

If an implementation requires changing:

* endpoint names
* request fields
* response fields
* event types
* ownership boundaries

the change should be discussed with the team and reflected in this document before dependent services are built around the old contract.

The API contract is the shared interface between the services.
