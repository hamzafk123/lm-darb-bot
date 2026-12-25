# Graph Report - lm-darb-bot  (2026-12-25)

## Corpus Check
- Corpus is ~1,605 words - fits in a single context window. You may not need a graph.

## Summary
- 68 nodes · 126 edges · 6 communities (5 shown, 1 thin omitted)
- Extraction: 76% EXTRACTED · 24% INFERRED · 0% AMBIGUOUS · INFERRED: 30 edges (avg confidence: 0.94)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- Claude Vision and App Setup
- Inventory Processing Rules
- Render Deployment and Dependencies
- WhatsApp Messaging
- Webhook Verification and Health
- Incoming Webhook Threading

## God Nodes (most connected - your core abstractions)
1. `process_inventory()` - 13 edges
2. `services` - 8 edges
3. `ask_json()` - 7 edges
4. `read_transfers()` - 7 edges
5. `handle_message()` - 7 edges
6. `send_text()` - 6 edges
7. `send_document()` - 6 edges
8. `read_count_photo()` - 6 edges
9. `health()` - 6 edges
10. `wa_headers()` - 5 edges

## Surprising Connections (you probably didn't know these)
- `ask_json()` --references--> `anthropic (dependency)`  [INFERRED]
  app.py → requirements.txt
- `read_count_photo()` --references--> `Inventory paper photo`  [INFERRED]
  app.py → README.md
- `read_count_photo()` --implements--> `Rule: unreadable number = 0`  [INFERRED]
  app.py → README.md
- `read_transfers()` --implements--> `Rule: products not in inventory are ignored`  [INFERRED]
  app.py → README.md
- `process_inventory()` --references--> `Décalage (stock discrepancy)`  [INFERRED]
  app.py → README.md

## Import Cycles
- None detected.

## Hyperedges (group relationships)
- **Photo-to-filled-INV flow** — readme_inventory_photo, readme_suivi_transferts, readme_inv_sheet, readme_stock_physique, readme_decalage [EXTRACTED 1.00]

## Communities (6 total, 1 thin omitted)

### Community 0 - "Claude Vision and App Setup"
Cohesion: 0.16
Nodes (4): ask_json(), norm(), read_count_photo(), ANTHROPIC_API_KEY

### Community 1 - "Inventory Processing Rules"
Cohesion: 0.21
Nodes (13): find_layout(), fmt(), inv_products(), process_inventory(), read_transfers(), to_num(), README: LM DARB WhatsApp bot, Décalage (stock discrepancy) (+5 more)

### Community 2 - "Render Deployment and Dependencies"
Cohesion: 0.13
Nodes (14): sheet_as_text(), key, sync, services, buildCommand, envVars, name, plan (+6 more)

### Community 3 - "WhatsApp Messaging"
Cohesion: 0.36
Nodes (9): download_media(), handle_message(), send_document(), send_text(), wa_headers(), ALLOWED_NUMBERS, PHONE_NUMBER_ID, WHATSAPP_TOKEN (+1 more)

### Community 4 - "Webhook Verification and Health"
Cohesion: 0.67
Nodes (3): health(), verify(), VERIFY_TOKEN

## Knowledge Gaps
- **1 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `process_inventory()` connect `Inventory Processing Rules` to `Claude Vision and App Setup`, `Render Deployment and Dependencies`, `WhatsApp Messaging`?**
  _High betweenness centrality (0.192) - this node is a cross-community bridge._
- **Are the 5 inferred relationships involving `process_inventory()` (e.g. with `Décalage (stock discrepancy)` and `INV sheet (xlsx template)`) actually correct?**
  _`process_inventory()` has 5 INFERRED edges - model-reasoned connections that need verification._
- **Should `Render Deployment and Dependencies` be split into smaller, more focused modules?**
  _Cohesion score 0.13333333333333333 - nodes in this community are weakly interconnected._
- **Are the 2 inferred relationships involving `ask_json()` (e.g. with `ANTHROPIC_API_KEY` and `anthropic (dependency)`) actually correct?**
  _`ask_json()` has 2 INFERRED edges - model-reasoned connections that need verification._
- **Are the 3 inferred relationships involving `read_transfers()` (e.g. with `Rule: PLATEAU PIZZA × 12 → PATON PIZZA` and `Suivi transferts sheet`) actually correct?**
  _`read_transfers()` has 3 INFERRED edges - model-reasoned connections that need verification._