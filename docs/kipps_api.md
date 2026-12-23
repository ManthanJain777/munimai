# Kipps AI API 1.0.0 (v1)

- **OAS:** 3.0.3
- **Base URL:** `https://backend.kipps.ai`
- **Schema:** https://backend.kipps.ai/api/schema/
- **Docs:** https://backend.kipps.ai/api/docs/
- **Scope:** Contacts, WhatsApp, and Webhooks (synced from official OpenAPI schema)

---

## Authentication

From OpenAPI `components.securitySchemes`:

```yaml
securitySchemes:
  ApiKey:
    type: apiKey
    in: header
    name: Authorization
```

> **Note:** The OpenAPI schema specifies the header name (`Authorization`) and scheme name (`ApiKey`), but does **not** document the prefix format. Verified live against `GET /api/v1/contacts/tags/`: `Authorization: Api-Key <KIPPS_API_KEY>` returns `HTTP 200`.

---

## Known Documentation Gaps (Unresolved)

Per Hard Rule 1, these items are **not** documented in `docs/kipps_api.md` or `https://backend.kipps.ai/api/schema/`:

1. **Free-form WhatsApp reply endpoint (inside 24h window):** No endpoint is documented to send free-form text/media replies. Only template-sending endpoints exist (`send-template`).
2. **Outbound webhook (Kipps → external server) payload schema:** The only webhook paths in the schema are **external → Kipps** campaign trigger endpoints (`/campaign/webhook/.../inbound/`). There is no schema for inbound WhatsApp message events delivered to our server, so event ID field, phone field, and **whether voice notes arrive as audio or text** are unknown.
3. **Webhook authenticity verification:** No signature header, HMAC algorithm, or token verification flow is documented. The `Whatsapp` schema contains a `whatsapp_webhook_token` field without documenting how it is transmitted or checked.

---

## Contacts

Contacts (people) of the current organization, with their phone number, email, tags and custom field values. Contacts are used by campaigns, WhatsApp chats and voice calls.

The contact list is returned one page at a time. To find contacts by name, phone number, email or tag name, send the query parameter `search`. To find them by source, assignee, a custom field or creation date, use `contact_filter`, and never page through every contact to filter them yourself. Use `page` and `page_size` (up to 1000) to move through pages.

> **WARNING:** Deleting a contact is permanent and cannot be undone. Before deleting, show the user which contact will be removed and get their confirmation. Never delete several contacts without explicit approval.

### `GET /api/v1/contacts/contacts/`

- **operationId:** `api_v1_contacts_contacts_list`
- **Security:** `ApiKey`
- **Query Parameters:**
  - `page` (integer, optional) — A page number within the paginated result set.
  - `page_size` (integer, optional) — Number of results to return per page (up to 1000).
  - `search` (string, optional) — A search term.
- **Response (`200 OK`):** `PaginatedContactList`

### `POST /api/v1/contacts/contacts/`

- **operationId:** `api_v1_contacts_contacts_create`
- **Security:** `ApiKey`
- **Content-Types:** `application/json`, `application/x-www-form-urlencoded`, `multipart/form-data`
- **Request Body:** `ContactCreateUpdateRequest`
- **Response (`201 Created`):** `ContactCreateUpdate`

### `GET /api/v1/contacts/contacts/{id}/`

- **operationId:** `api_v1_contacts_contacts_retrieve`
- **Security:** `ApiKey`
- **Path Parameters:** `id` (string `uuid`, required)
- **Response (`200 OK`):** `Contact`

### `PUT /api/v1/contacts/contacts/{id}/`

- **operationId:** `api_v1_contacts_contacts_update`
- **Security:** `ApiKey`
- **Path Parameters:** `id` (string `uuid`, required)
- **Request Body:** `ContactCreateUpdateRequest`
- **Response (`200 OK`):** `ContactCreateUpdate`

### `PATCH /api/v1/contacts/contacts/{id}/`

- **operationId:** `api_v1_contacts_contacts_partial_update`
- **Security:** `ApiKey`
- **Path Parameters:** `id` (string `uuid`, required)
- **Request Body:** `PatchedContactCreateUpdateRequest`
- **Response (`200 OK`):** `ContactCreateUpdate`

### `GET /api/v1/contacts/tags/`

- **operationId:** `api_v1_contacts_tags_list`
- **Security:** `ApiKey`
- **Response (`200 OK`):** `Tag[]`

### `POST /api/v1/contacts/tags/`

- **operationId:** `api_v1_contacts_tags_create`
- **Security:** `ApiKey`
- **Content-Types:** `application/json`, `application/x-www-form-urlencoded`, `multipart/form-data`
- **Request Body:** `TagRequest`
- **Response (`201 Created`):** `Tag`

### `GET /api/v1/contacts/tags/{id}/`

- **operationId:** `api_v1_contacts_tags_retrieve`
- **Security:** `ApiKey`
- **Path Parameters:** `id` (string `uuid`, required)
- **Response (`200 OK`):** `Tag`

### `PUT /api/v1/contacts/tags/{id}/`

- **operationId:** `api_v1_contacts_tags_update`
- **Security:** `ApiKey`
- **Path Parameters:** `id` (string `uuid`, required)
- **Request Body:** `TagRequest`
- **Response (`200 OK`):** `Tag`

### `PATCH /api/v1/contacts/tags/{id}/`

- **operationId:** `api_v1_contacts_tags_partial_update`
- **Security:** `ApiKey`
- **Path Parameters:** `id` (string `uuid`, required)
- **Request Body:** `PatchedTagRequest`
- **Response (`200 OK`):** `Tag`

### Other Contact Endpoints

- `GET /api/v1/contacts/contacts/{id}/contact-filters/`
- `GET /api/v1/contacts/contacts/{id}/exclude-values/`
- `POST /api/v1/contacts/contacts/{id}/save-contact-filters/` — Add or update campaign audience
- `GET /api/v1/contacts/contacts/assignees/`
- `POST /api/v1/contacts/contacts/bulk_upload/`
- `POST /api/v1/contacts/contacts/bulk_upload_text/`
- `GET /api/v1/contacts/contacts/export_csv/`
- `POST /api/v1/contacts/contacts/filter/`
- `POST /api/v1/contacts/contacts/from-call/`
- `GET /api/v1/contacts/custom-fields/`
- `POST /api/v1/contacts/custom-fields/`
- `GET /api/v1/contacts/custom-fields/{id}/`
- `PUT /api/v1/contacts/custom-fields/{id}/`
- `PATCH /api/v1/contacts/custom-fields/{id}/`
- `GET /api/v1/contacts/fields-names/`
- `POST /api/v1/contacts/filter/`
- `GET /api/v1/contacts/view-details/{phone_number}/`

---

## WhatsApp

### `GET /integrations/external/whatsapp/agents/`

- **operationId:** `integrations_external_whatsapp_agents_list`
- **Security:** `ApiKey`
- **Response (`200 OK`):** `ExternalWhatsAppAgent[]`

### `GET /integrations/external/whatsapp/templates/`

- **operationId:** `integrations_external_whatsapp_templates_list`
- **Security:** `ApiKey`
- **Query Parameters:**
  - `agent_uuid` (string, optional) — WhatsApp agent UUID.
- **Response (`200 OK`):** `ExternalWhatsAppTemplate[]`

### `GET /integrations/external/whatsapp/template-fields/`

- **operationId:** `integrations_external_whatsapp_template_fields_list`
- **Security:** `ApiKey`
- **Query Parameters:**
  - `agent_uuid` (string, optional) — WhatsApp agent UUID.
  - `template_id` (string, required) — WhatsApp template name/ID.
- **Response (`200 OK`):** `ExternalWhatsAppTemplateField[]`

### `POST /integrations/external/whatsapp/send-template/`

- **operationId:** `integrations_external_whatsapp_send_template_create`
- **Security:** `ApiKey`
- **Content-Types:** `application/json`, `application/x-www-form-urlencoded`, `multipart/form-data`
- **Request Body:** `ExternalWhatsAppSendTemplateRequestRequest`
- **Response (`200 OK`):** `object` (`additionalProperties: {}`)

### `POST /integrations/whatsapp-agent/send-template/`

- **operationId:** `integrations_whatsapp_agent_send_template_create`
- **Security:** `ApiKey`
- **Content-Types:** `application/json`, `application/x-www-form-urlencoded`, `multipart/form-data`
- **Request Body:** `SendAgentWhatsAppTemplateRequestRequest`
- **Response (`200 OK`):** `object` (`additionalProperties: {}`)

### `GET /integrations/get-whatsapp-templates/`

- **operationId:** `integrations_get_whatsapp_templates_retrieve`
- **Security:** `ApiKey`
- **Query Parameters:**
  - `chatbot_id` (string, optional) — Chatbot UUID.
  - `whatsapp_agent_id` (string, optional) — WhatsApp agent UUID.
  - `whatsapp_number_id` (integer, optional) — WhatsApp number ID.
- **Response (`200 OK`):** `object` (`additionalProperties: {}`)

### `GET /integrations/whatsapp-conversation-by-number/`

- **operationId:** `integrations_whatsapp_conversation_by_number_retrieve`
- **Security:** `ApiKey`
- **Query Parameters:**
  - `agent` (string, optional) — WhatsApp agent UUID, or `'all'`.
  - `campaign` (string, optional) — Campaign UUID, or `'all'`.
  - `has_user_replied` (boolean, optional) — Only include conversations with user replies.
  - `page` (integer, optional) — Page number.
  - `page_size` (integer, optional) — Page size (max 100).
  - `search` (string, optional) — Filter by phone number or profile name.
- **Response (`200 OK`):** `object` (`additionalProperties: {}`)

### `GET /integrations/whatsapp-user/`

- **operationId:** `integrations_whatsapp_user_list`
- **Security:** `ApiKey`
- **Response (`200 OK`):** `Whatsapp[]`

### `GET /campaign/whatsapp-status/{campaign_uuid}/`

- **operationId:** `campaign_whatsapp_status_list`
- **Security:** `ApiKey`
- **Path Parameters:** `campaign_uuid` (string `uuid`, required)
- **Response (`200 OK`):** `LeadStatus[]`

---

## Webhooks (External → Kipps Only)

> **Important:** These endpoints receive events **into Kipps** to trigger a campaign workflow. They do **not** document webhooks that Kipps sends out to external servers.

### `POST /campaign/webhook/{campaign_uuid}/inbound/`

- **operationId:** `campaign_webhook_inbound_create`
- **Security:** `ApiKey`
- **Description:** Inbound endpoint for the workflow builder's API/Webhook trigger node — an external system (CRM, website form, ad platform) POSTs a lead here, and it starts one Temporal workflow execution for that lead, entering the campaign's workflow graph. The body is one contact object, or up to `MAX_CONTACTS_PER_REQUEST` contacts as a JSON array (or `{"contacts": [...]}`); each contact starts its own workflow execution.
- **Path Parameters:** `campaign_uuid` (string `uuid`, required)
- **Request Body:** `object` (`additionalProperties: {}`) — `application/json`, `application/x-www-form-urlencoded`, or `multipart/form-data`
- **Response (`200 OK`):** `object` (`additionalProperties: {}`)

### `POST /campaign/webhook/{campaign_uuid}/{node_id}/inbound/`

- **operationId:** `campaign_webhook_inbound_create_2`
- **Security:** `ApiKey`
- **Description:** Same as above, targeting a specific `node_id` in the campaign workflow graph.
- **Path Parameters:**
  - `campaign_uuid` (string `uuid`, required)
  - `node_id` (string, required)
- **Request Body:** `object` (`additionalProperties: {}`)
- **Response (`200 OK`):** `object` (`additionalProperties: {}`)

---

## Exact Schemas (from OpenAPI `/api/schema/`)

### `Contact`

```yaml
type: object
properties:
  id:
    type: string
    format: uuid
    readOnly: true
  first_name:
    type: string
    nullable: true
    maxLength: 255
  last_name:
    type: string
    nullable: true
    maxLength: 255
  phone_number:
    type: string
    description: The primary unique identifier for a contact within an organization
    maxLength: 50
  country_code:
    type: string
    description: Country code or prefix (e.g. +91, 91, 0, or empty)
    maxLength: 10
  national_number:
    type: string
    description: Phone number without the country code
    maxLength: 40
  email:
    type: string
    format: email
    nullable: true
    description: The contact's email address.
    maxLength: 254
  tags:
    type: array
    items:
      $ref: '#/components/schemas/Tag'
    readOnly: true
  custom_fields:
    readOnly: true
  source:
    enum:
      - CSV
      - META_ADS
      - GOOGLE_ADS
      - ZOHO_CRM
      - LINKEDIN_ADS
      - GOOGLE_SHEET
      - WEB_CALL
      - PHONE_CALL
      - WHATSAPP
      - WORKFLOW_WEBHOOK
      - VOICE_CALL
      - MANUAL
      - MCP
      - ''
      - null
    type: string
    nullable: true
  assignee:
    type: string
    format: uuid
    nullable: true
  assignee_name:
    type: string
    nullable: true
    readOnly: true
  created_at:
    type: string
    format: date-time
    readOnly: true
  updated_at:
    type: string
    format: date-time
    readOnly: true
```

### `ContactCreateUpdate` / `ContactCreateUpdateRequest`

```yaml
type: object
properties:
  first_name:
    type: string
    nullable: true
    maxLength: 255
  last_name:
    type: string
    nullable: true
    maxLength: 255
  phone_number:
    type: string
    minLength: 1 # in Request schema
    maxLength: 50
    description: The primary unique identifier for a contact within an organization
  country_code:
    type: string
    maxLength: 10
    description: Country code or prefix (e.g. +91, 91, 0, or empty)
  national_number:
    type: string
    maxLength: 40
    description: Phone number without the country code
  email:
    type: string
    format: email
    nullable: true
    maxLength: 254
  tags:
    type: array
    items:
      type: string
      minLength: 1 # in Request schema
    description: List of tag names to associate with the contact
  custom_fields:
    description: Custom field values as key-value pairs
  source:
    enum:
      - CSV
      - META_ADS
      - GOOGLE_ADS
      - ZOHO_CRM
      - LINKEDIN_ADS
      - GOOGLE_SHEET
      - WEB_CALL
      - PHONE_CALL
      - WHATSAPP
      - WORKFLOW_WEBHOOK
      - VOICE_CALL
      - MANUAL
      - MCP
      - ''
      - null
    type: string
    nullable: true
  assignee:
    type: string
    format: uuid
    nullable: true
```

`PatchedContactCreateUpdateRequest` has the same fields, all optional.

### `PaginatedContactList`

```yaml
type: object
required: [count, results]
properties:
  count: { type: integer }
  next: { type: string, nullable: true, format: uri }
  previous: { type: string, nullable: true, format: uri }
  results:
    type: array
    items: { $ref: '#/components/schemas/Contact' }
```

### `Tag`

```yaml
type: object
required: [created_at, id, name, updated_at]
properties:
  id: { type: string, format: uuid, readOnly: true }
  name: { type: string, maxLength: 255, description: "The tag's display name" }
  created_at: { type: string, format: date-time, readOnly: true }
  updated_at: { type: string, format: date-time, readOnly: true }
```

### `TagRequest`

```yaml
type: object
required: [name]
properties:
  name: { type: string, minLength: 1, maxLength: 255, description: "The tag's display name" }
```

### `PatchedTagRequest`

```yaml
type: object
properties:
  name: { type: string, minLength: 1, maxLength: 255, description: "The tag's display name" }
```

### `ExternalWhatsAppAgent`

```yaml
type: object
required: [id, name, template_count]
properties:
  id: { type: string, format: uuid }
  name: { type: string }
  template_count: { type: integer }
```

### `ExternalWhatsAppTemplate`

```yaml
type: object
required: [category, id, language, name]
properties:
  id: { type: string }
  name: { type: string }
  language: { type: string, nullable: true }
  category: { type: string, nullable: true }
```

### `ExternalWhatsAppTemplateField`

```yaml
type: object
required: [label, name, required, type]
properties:
  name: { type: string }
  label: { type: string }
  type: { type: string }
  required: { type: boolean }
```

### `ExternalWhatsAppSendTemplateRequestRequest`

```yaml
type: object
required: [template_name, to]
properties:
  agent_uuid: { type: string, format: uuid, nullable: true }
  to:
    description: Recipient phone number or list of phone numbers.
  template_name: { type: string, minLength: 1 }
  parameters: {}
  conversation_id: { type: string, format: uuid, nullable: true }
  template_components: { nullable: true }
```

### `SendAgentWhatsAppTemplateRequestRequest`

```yaml
type: object
required: [template_name, to]
properties:
  agent_uuid: { type: string, format: uuid, nullable: true }
  to:
    description: Recipient phone number or list of phone numbers.
  template_name: { type: string, minLength: 1 }
  parameters: {}
  conversation_id: { type: string, format: uuid, nullable: true }
  template_components: { nullable: true }
  whatsapp_number: { type: string, minLength: 1 }
```

### `LeadStatus`

```yaml
type: object
required: [uuid, whatsapp_message_status]
properties:
  uuid: { type: string, format: uuid, readOnly: true }
  whatsapp_message_status:
    allOf: [{ $ref: '#/components/schemas/WhatsappStatusMessage' }]
    readOnly: true
```

### `Whatsapp`

```yaml
type: object
required: [id]
properties:
  id: { type: integer, readOnly: true }
  uuid: { type: string, format: uuid, nullable: true }
  whatsapp_number: { type: string, nullable: true, maxLength: 100 }
  code: { type: string, nullable: true, maxLength: 1000 }
  whatsapp_webhook_token: { type: string, nullable: true, maxLength: 100 }
  whatsapp_phone_no_id: { type: string, nullable: true, maxLength: 100 }
  whatsapp_account_id: { type: string, nullable: true, maxLength: 100 }
  whatsapp_access_token: { type: string, nullable: true }
  is_freshchat: { type: boolean }
  freshchat_api_token: { type: string, nullable: true }
  freshchat_agent_id: { type: string, nullable: true, maxLength: 255 }
  freshchat_base_url: { type: string, nullable: true, maxLength: 255 }
  freshchat_group_id: { type: string, nullable: true, maxLength: 255 }
  freshchat_channel_id: { type: string, nullable: true, maxLength: 255 }
  additional_data: { nullable: true }
  is_coexistence: { type: boolean }
  is_switch_allowed: { type: boolean, nullable: true }
  is_contact_sale_enabled: { type: boolean, nullable: true }
  manual_reply_enabled: { type: boolean }
  status:
    enum: [active, disconnected]
    type: string
  connected_at: { type: string, format: date-time, nullable: true }
  disconnected_at: { type: string, format: date-time, nullable: true }
  max_conversation_time_minutes: { type: integer, minimum: 1, maximum: 1440 }
  user: { type: integer, nullable: true }
  organization: { type: string, format: uuid, nullable: true }
  chatbot: { type: string, format: uuid, nullable: true }
  whatsapp_agent: { type: string, format: uuid, nullable: true }
```

### `WhatsappStatusMessage`

```yaml
type: object
required: [created_at]
properties:
  delivery_status:
    enum: [delivery_failed, sent, delivered, read, replied, '', null]
    type: string
    nullable: true
  created_at: { type: string, format: date-time, readOnly: true }
  error_message: { type: string, nullable: true }
```
