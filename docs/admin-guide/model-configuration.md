# Model Configuration

This guide covers how to configure AI models for text generation in Speakr, including support for OpenAI's GPT-5 series and other language models.

## Overview

Speakr uses AI models for several key features:

- **Summary Generation**: Creating intelligent summaries of your transcriptions
- **Title Generation**: Automatically generating descriptive titles for recordings
- **Event Extraction**: Identifying calendar-worthy events from conversations
- **Interactive Chat**: Answering questions about your recordings
- **Speaker Identification**: Detecting speaker names from conversation context

These features are powered by large language models (LLMs) configured through your `.env` file.

## Basic Configuration

The text generation model is configured using three environment variables:

```bash
TEXT_MODEL_BASE_URL=https://openrouter.ai/api/v1
TEXT_MODEL_API_KEY=your_api_key_here
TEXT_MODEL_NAME=openai/gpt-4o-mini
```

### Choosing a Provider

**OpenRouter** (recommended for most users): Provides access to multiple AI models through a single API, often at competitive prices. Supports GPT-4, Claude, and many other models. Configure using `TEXT_MODEL_BASE_URL=https://openrouter.ai/api/v1`.

**OpenAI Direct**: Use OpenAI's API directly for access to their latest models including GPT-5. Configure using `TEXT_MODEL_BASE_URL=https://api.openai.com/v1`. This option is required for GPT-5 models with their specialized parameters.

**Custom Endpoints**: Speakr works with any OpenAI-compatible API endpoint, including self-hosted solutions like LocalAI, Ollama with OpenAI compatibility, or enterprise API gateways.

**Local servers without a key**: `TEXT_MODEL_API_KEY` is optional. Leave it unset for a server that needs no key, such as Ollama, vLLM or llama.cpp on your own network; set only `TEXT_MODEL_BASE_URL` and `TEXT_MODEL_NAME`.

**Google Gemini (OpenAI-compatible)**: Google exposes Gemini models behind an OpenAI-compatible URL. Point Speakr at it like any other base URL:

```bash
TEXT_MODEL_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
TEXT_MODEL_API_KEY=your_google_api_key
TEXT_MODEL_NAME=gemini-2.0-flash
```

No special connector is needed; Speakr's standard LLM client works with the endpoint directly.

**TrustedRouter**: [TrustedRouter](https://trustedrouter.com/docs?utm_source=speakr) is an OpenAI-compatible gateway to models from many providers. Use the model IDs from its [public list](https://api.trustedrouter.com/v1/models), including the vendor prefix, and an API key from its [console](https://trustedrouter.com/console/api-keys?utm_source=speakr):

```bash
TEXT_MODEL_BASE_URL=https://api.trustedrouter.com/v1
TEXT_MODEL_API_KEY=your_trustedrouter_api_key
TEXT_MODEL_NAME=deepseek/deepseek-v4-flash
```

In the admin settings, **Discover models** lists all of its text models for this address. The cost it reports for each request is counted in the [statistics](statistics.md#usage-and-cost).

## GPT-5 Support

Speakr fully supports OpenAI's GPT-5 model family, automatically detecting and adjusting API parameters when you use GPT-5 models with the official OpenAI API.

### Requirements

- **OpenAI Python SDK**: Version 2.2.0 or higher (included in `requirements.txt`)
- **OpenAI API**: Must use `TEXT_MODEL_BASE_URL=https://api.openai.com/v1`
- **Valid API Key**: An OpenAI API key with GPT-5 access

### Supported GPT-5 Models

- **gpt-5**: Best for complex reasoning, broad world knowledge, and code-heavy tasks
- **gpt-5-mini**: Cost-optimized reasoning and chat; balances speed, cost, and capability
- **gpt-5-nano**: High-throughput tasks, especially simple instruction-following
- **gpt-5-chat-latest**: Latest GPT-5 chat model

### Key Differences from GPT-4

GPT-5 models use different parameters than previous models:

**Unsupported Parameters** (will cause errors if used):

- `temperature` - Replaced by `reasoning_effort` and `verbosity`
- `top_p` - Not supported
- `logprobs` - Not supported

**New GPT-5 Parameters**:

**Reasoning Effort**: Controls how many reasoning tokens the model generates before producing a response.

- **minimal**: Fastest responses, minimal reasoning tokens (best for simple tasks)
- **low**: Fast responses with basic reasoning
- **medium**: Balanced reasoning and speed (default, recommended)
- **high**: Maximum reasoning for complex tasks like coding and multi-step planning

**Verbosity**: Controls how many output tokens are generated.

- **low**: Concise responses
- **medium**: Balanced detail (default)
- **high**: Thorough explanations and detailed code

**Token Limits**: GPT-5 uses `max_completion_tokens` instead of `max_tokens`.

### Configuring GPT-5

Add these settings to your `.env` file:

```bash
# Use OpenAI API endpoint
TEXT_MODEL_BASE_URL=https://api.openai.com/v1
TEXT_MODEL_API_KEY=your_openai_api_key
TEXT_MODEL_NAME=gpt-5-mini

# GPT-5 specific parameters (optional, defaults shown)
GPT5_REASONING_EFFORT=medium
GPT5_VERBOSITY=medium
```

### GPT-5 Configuration Examples

**Fast Summarization (Low Cost)**:
```bash
TEXT_MODEL_NAME=gpt-5-nano
GPT5_REASONING_EFFORT=minimal
GPT5_VERBOSITY=low
```

**Standard Usage (Recommended)**:
```bash
TEXT_MODEL_NAME=gpt-5-mini
GPT5_REASONING_EFFORT=medium
GPT5_VERBOSITY=medium
```

**Complex Analysis (High Quality)**:
```bash
TEXT_MODEL_NAME=gpt-5
GPT5_REASONING_EFFORT=high
GPT5_VERBOSITY=high
```

### Automatic Detection

Speakr automatically detects when you're using:

1. A GPT-5 model (based on model name)
2. The official OpenAI API (based on base URL containing `api.openai.com`)

### GPT-5 Through Azure AI Foundry and Other Gateways

The automatic detection only activates on the official OpenAI API URL. If you serve a GPT-5 model through Azure AI Foundry or another gateway, requests fail with an error such as `Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead.` In that case, force GPT-5 parameter handling explicitly:

```bash
# Force GPT-5 parameters (reasoning_effort, verbosity, max_completion_tokens)
# regardless of the base URL
GPT5_FORCE_MODE=true

# Same, for a separately configured chat model (not inherited from the above)
# CHAT_GPT5_FORCE_MODE=true

# Same, for a separately configured translation model (not inherited from the above)
# TRANSLATION_GPT5_FORCE_MODE=true
```

When both conditions are met, Speakr automatically:

- Removes `temperature` parameter from API calls
- Adds `reasoning_effort` parameter
- Adds `verbosity` parameter
- Uses `max_completion_tokens` instead of `max_tokens`
- Logs that GPT-5 parameters are being used

Check your logs for confirmation:
```
Using GPT-5 model: gpt-5-mini - applying GPT-5 specific parameters
```

### Using GPT-5 Through OpenRouter

If you use GPT-5 models through OpenRouter or other proxy services, the automatic GPT-5 parameter handling will **not** activate. These services typically handle parameter translation themselves, so Speakr uses standard parameters (temperature, max_tokens, etc.).

### Use Cases

**Summarization**:

- Fast summaries: `gpt-5-nano` with `minimal` effort and `low` verbosity
- Standard summaries: `gpt-5-mini` with `medium` effort and `medium` verbosity
- Detailed summaries: `gpt-5` with `medium` effort and `high` verbosity

**Chat**:

- Quick Q&A: `gpt-5-mini` with `minimal` effort and `low` verbosity
- Standard conversation: `gpt-5-mini` with `low` effort and `medium` verbosity
- Complex analysis: `gpt-5` with `high` effort and `medium` verbosity

### Troubleshooting GPT-5

**Error: "Unsupported parameter 'temperature'"**

This means GPT-5 detection failed. Check that:

1. `TEXT_MODEL_BASE_URL` contains `api.openai.com`
2. `TEXT_MODEL_NAME` starts with `gpt-5` or is one of: `gpt-5`, `gpt-5-mini`, `gpt-5-nano`, `gpt-5-chat-latest`

**Error: "Invalid reasoning_effort value"**

Valid values are: `minimal`, `low`, `medium`, `high`

**Error: "Invalid verbosity value"**

Valid values are: `low`, `medium`, `high`

### Migrating from GPT-4 to GPT-5

1. **Update dependencies** (required for GPT-5):
   ```bash
   pip install -r requirements.txt
   ```
   This upgrades the OpenAI SDK to version 2.2.0 or higher.

2. Update your `.env` file:
   ```bash
   TEXT_MODEL_NAME=gpt-5-mini  # or gpt-5, gpt-5-nano
   ```

3. Add GPT-5 parameters (optional):
   ```bash
   GPT5_REASONING_EFFORT=medium
   GPT5_VERBOSITY=medium
   ```

4. Restart Speakr:
   ```bash
   docker compose restart
   ```

5. Check logs for confirmation:
   ```
   Using GPT-5 model: gpt-5-mini - applying GPT-5 specific parameters
   ```

### Performance Considerations

- **Cost**: `gpt-5-nano` < `gpt-5-mini` < `gpt-5`
- **Speed**: `minimal` < `low` < `medium` < `high` reasoning effort
- **Quality**: Generally increases with model size and reasoning effort
- **Token usage**: Higher verbosity = more output tokens

For most use cases, we recommend:

- **Model**: `gpt-5-mini`
- **Reasoning**: `medium`
- **Verbosity**: `medium`

This provides a good balance of cost, speed, and quality.

## Separate Chat Model Configuration

Speakr allows you to configure a separate model specifically for real-time chat interactions, while using a different model for background tasks like summarization and title generation. This enables you to:

- **Use different service tiers**: Configure a faster, more expensive model for interactive chat while using a cheaper model for background processing
- **Optimize costs**: Use a budget-friendly model for summarization while keeping a high-quality model for chat
- **Balance speed and quality**: Prioritize low latency for chat while accepting slower processing for summaries

### Configuration

Add these optional environment variables to your `.env` file:

```bash
# Chat Model Configuration (Optional)
# If not set, chat will use TEXT_MODEL_* settings
CHAT_MODEL_API_KEY=your_chat_api_key
CHAT_MODEL_BASE_URL=https://openrouter.ai/api/v1
CHAT_MODEL_NAME=openai/gpt-4o
```

### Fallback Behavior

| Configuration | Behavior |
|--------------|----------|
| No `CHAT_MODEL_*` variables set | Chat uses `TEXT_MODEL_*` settings (default) |
| Only `CHAT_MODEL_NAME` set | Falls back to `TEXT_MODEL_*` (a key or a base URL is required) |
| Only `CHAT_MODEL_API_KEY` set | Falls back to `TEXT_MODEL_*` (model name required) |
| `CHAT_MODEL_API_KEY` + `CHAT_MODEL_NAME` set | Uses chat config with `TEXT_MODEL_BASE_URL` |
| `CHAT_MODEL_BASE_URL` + `CHAT_MODEL_NAME` set | Uses a dedicated chat server; no key is sent unless `CHAT_MODEL_API_KEY` is set (suits a local server) |
| All `CHAT_MODEL_*` variables set | Uses fully dedicated chat configuration |

`TEXT_MODEL_API_KEY` is sent only to the server of `TEXT_MODEL_BASE_URL`, also when a text profile is assigned in System Settings. For a chat model on another server, `CHAT_MODEL_API_KEY` is used, or no key.

### GPT-5 Settings for Chat

If you use GPT-5 models for chat, you can configure separate GPT-5 parameters:

```bash
# Chat-specific GPT-5 settings (optional)
# Falls back to GPT5_* settings if not specified
CHAT_GPT5_REASONING_EFFORT=medium
CHAT_GPT5_VERBOSITY=medium
```

### Example Configurations

**Cheap Summarization + Premium Chat**:
```bash
# Background tasks: Use budget model
TEXT_MODEL_BASE_URL=https://openrouter.ai/api/v1
TEXT_MODEL_API_KEY=your_openrouter_key
TEXT_MODEL_NAME=openai/gpt-4o-mini

# Interactive chat: Use premium model
CHAT_MODEL_API_KEY=your_openai_key
CHAT_MODEL_BASE_URL=https://api.openai.com/v1
CHAT_MODEL_NAME=gpt-5-mini
CHAT_GPT5_REASONING_EFFORT=low
CHAT_GPT5_VERBOSITY=medium
```

**Same Provider, Different Models**:
```bash
# Background tasks: Smaller model
TEXT_MODEL_BASE_URL=https://openrouter.ai/api/v1
TEXT_MODEL_API_KEY=your_api_key
TEXT_MODEL_NAME=google/gemini-2.5-flash-lite

# Interactive chat: Larger model (same provider)
CHAT_MODEL_NAME=openai/gpt-4o
# Note: CHAT_MODEL_API_KEY not needed if using same key
# Note: CHAT_MODEL_BASE_URL not needed if using same endpoint
```

**Different Service Tiers (OpenAI)**:
```bash
# Background tasks: Standard tier
TEXT_MODEL_BASE_URL=https://api.openai.com/v1
TEXT_MODEL_API_KEY=your_standard_tier_key
TEXT_MODEL_NAME=gpt-4o-mini

# Interactive chat: Priority tier for faster responses
CHAT_MODEL_API_KEY=your_priority_tier_key
CHAT_MODEL_NAME=gpt-4o
```

### When to Use Separate Chat Models

**Recommended for**:

- High-volume deployments where chat responsiveness is critical
- Users who need different service tiers for different operations
- Cost optimization when chat usage is significantly higher than summarization

**Not needed for**:

- Small deployments with low usage
- When using the same model for all operations is acceptable
- Simple setups where configuration simplicity is preferred

## Separate Translation Model Configuration

Speakr can translate recordings with a dedicated model instead of the text model used for summaries and titles. This lets you send translation to a cheaper, faster or multilingual model while keeping the text model for the rest of the application. Speaker labels and timestamps are preserved regardless of the model; the model only translates the spoken text.

The dedicated model is used for both manual translations and automatic translation after transcription. Translation token usage is recorded under the `translation` operation type, so it is separated from summaries and chat in the token statistics.

### Configuration

Add these optional environment variables to your `.env` file:

```bash
# Translation Model Configuration (Optional)
# If not set, translation uses the TEXT_MODEL_* settings
TRANSLATION_MODEL_API_KEY=your_translation_api_key
TRANSLATION_MODEL_BASE_URL=https://openrouter.ai/api/v1
TRANSLATION_MODEL_NAME=openai/gpt-4o-mini
```

A dedicated translation model needs `TRANSLATION_MODEL_NAME` and either its own key or its own base URL. Without both parts, Speakr falls back to the text model.

### Fallback Behavior

| Configuration | Behavior |
|--------------|----------|
| No `TRANSLATION_MODEL_*` variables set | Translation uses `TEXT_MODEL_*` settings (default) |
| Only `TRANSLATION_MODEL_NAME` set | Falls back to `TEXT_MODEL_*` (a key or a base URL is required) |
| Only `TRANSLATION_MODEL_API_KEY` set | Falls back to `TEXT_MODEL_*` (model name required) |
| `TRANSLATION_MODEL_API_KEY` + `TRANSLATION_MODEL_NAME` set | Uses translation config with `TEXT_MODEL_BASE_URL` |
| `TRANSLATION_MODEL_BASE_URL` + `TRANSLATION_MODEL_NAME` set | Uses a dedicated translation server; no key is sent unless `TRANSLATION_MODEL_API_KEY` is set (suits a local server) |
| All `TRANSLATION_MODEL_*` variables set | Uses fully dedicated translation configuration |

`TEXT_MODEL_API_KEY` is sent only to the server of `TEXT_MODEL_BASE_URL`, also when a text profile is assigned in System Settings. For a translation model on another server, set `TRANSLATION_MODEL_API_KEY`, or leave it unset for a local server that needs no authentication.

### Example Configuration

```bash
# Summaries, titles and chat: general-purpose model
TEXT_MODEL_BASE_URL=https://openrouter.ai/api/v1
TEXT_MODEL_API_KEY=your_openrouter_key
TEXT_MODEL_NAME=openai/gpt-4o-mini

# Translation: cheaper multilingual model on the same provider
TRANSLATION_MODEL_NAME=google/gemini-2.5-flash-lite
TRANSLATION_MODEL_API_KEY=your_openrouter_key
# Note: TRANSLATION_MODEL_BASE_URL not needed when the text model uses the same endpoint
```

### When to Use a Separate Translation Model

**Recommended for**:

- Translating long or numerous transcripts where a cheaper model is sufficient
- Deployments that need a model with better coverage of the target languages
- Routing translation to a local server while summaries and chat use a hosted API

**Not needed for**:

- Small deployments where the text model already translates well
- When using the same model for all operations is acceptable
- When translation is disabled and no user will trigger it manually

## Admin-Managed Language Models

The **Language models** section of the admin page configures model providers in
the browser and chooses which model each role uses. It is an optional
alternative to the `.env` variables described above. A role with no model
assigned keeps using its environment configuration, so an installation that
never adds a model behaves as before.

!!! note "An empty model list changes nothing"
    Until a model is added and assigned, every role keeps using its environment
    configuration. This is also the state after an upgrade, so nothing changes
    until you act in the panel.

### Where to Find It

Open the **Admin** page, select the **System settings** tab, and use the
**Language models** panel. It lists the configured models with an **Add model**
button and has a **Role assignments** block below the list. Only site
administrators can open it.

### Storage

The models and assignments are stored as one JSON document in the
`llm_config_json` system setting. Its `models` array holds the configured
profiles, and its `assignments` object names the model id used by each role, or
`null` for the environment.

The setting does not appear in the raw settings list on the same tab and cannot
be edited there. The settings list leaves the key out, and a save for it is
refused as a setting managed elsewhere. Manage it only through the panel.

The API key of a profile is stored in the same document, in clear text, because
the language model client needs the value. The key is therefore in the database
and in every backup or copy of it, as the keys in `.env` are in the copies of
that file; protect database backups accordingly. The application does not
encrypt the database; see [Privacy and regulated data](privacy.md).

A stored key is write-only. No answer of the admin API contains it: a stored
key reads as `***` and no key as an empty value, in the model list and in the
role details alike, and the panel never receives the key. The edit form can
keep a key, replace it with a new one, or remove it. A stored key is bound to
the base URL it was saved with: a Save that changes the base URL asks for the
key again, and a test against another URL does not send the stored key.

### Roles

| Role | Used for | Environment prefix |
| --- | --- | --- |
| `text` | Summaries, titles and every other text task | `TEXT_MODEL_*` |
| `chat` | Recording chat and Ask Ambrose, including its query routing and search terms | `CHAT_MODEL_*` |
| `translation` | Transcript translation | `TRANSLATION_MODEL_*` |

The role identifiers are `text`, `chat` and `translation`; the panel translates
their display names. The admin API also accepts `ambrose` and `inquire` as
aliases for `chat`, because both features use that role.

A dedicated environment configuration for `chat` or `translation` needs
`<PREFIX>_MODEL_NAME` and either `<PREFIX>_MODEL_API_KEY` or
`<PREFIX>_MODEL_BASE_URL`; for example `CHAT_MODEL_NAME` with
`CHAT_MODEL_BASE_URL`. The fallback rules for those variables are described
under [Separate Chat Model
Configuration](#separate-chat-model-configuration) and [Separate Translation
Model Configuration](#separate-translation-model-configuration).

### How a Role Is Resolved

For each request, Speakr resolves a role in this order:

1. The profile assigned to the role.
2. For `chat` and `translation`, the role's own environment configuration, when
   it is complete.
3. For `chat` and `translation`, the text configuration: the assigned text
   profile when the `text` role has one, otherwise the `TEXT_MODEL_*` values.
   The role then reports **Uses the text model**.

The `text` role has no further fallback: it uses its assigned profile, otherwise
`TEXT_MODEL_*`. A role with none of these is **Not configured**.

| Badge | Meaning |
| --- | --- |
| Profile label | The role uses that profile |
| Environment | The role uses its own environment configuration |
| Uses the text model | The role inherits the text configuration |
| Not configured | No usable configuration for the role |

An assignment to an id that is no longer in the list is read as unassigned. The
role resolves exactly as if it had no assignment, and the select shows
**Environment configuration**.

### Add or Edit a Model

- **Label**: required, up to 80 characters, and unique regardless of case. It
  identifies the profile in lists and badges.
- **Base URL**: required, starts with `http://` or `https://`, and a trailing
  slash is removed. Example: `https://openrouter.ai/api/v1`.
- **Model name**: required. Type the provider's model id, or use **Discover
  models** to choose from the list the provider reports.
- **API key**: optional. Leave it empty for a provider that needs no key.
- **Request parameters**: optional JSON object whose fields are added to every
  request to this model, as `TEXT_MODEL_EXTRA_BODY` does for the environment
  configuration. Example: `{"reasoning": {"effort": "low"}}`.
- **GPT-5**: optional. Force GPT-5 request options, reasoning effort and
  verbosity.

At most 12 models can be configured. At that limit the **Add model** button is
hidden; delete a model to add another. Existing configurations with more models
keep working and can still be edited.

**Discover models** asks the provider for `{base_url}/models` with the key from
the form and waits up to 20 seconds. When you edit a saved model, leave the key
field empty and keep the base URL unchanged, the saved key is used unless you
tick **Remove the stored API key**. A changed base URL is contacted without the
saved key; enter the key for that provider in the field. The provider must
expose an OpenAI-compatible models route. Some providers do not, so you can type
the model name instead.

**Test** on a saved row asks the provider for its models with the saved values
and reports how many it lists. It does not change the profile.

The model list shows a stored key as `********`, and **No key** when none is
stored. On edit the API key field is empty, with `********` as its placeholder
when a key is stored. Leave the field empty to keep the stored key while the
base URL does not change, type a new key to replace it, or tick **Remove the
stored API key**. Changing the base URL requires the key again, or **Remove the
stored API key** to save the profile without one. The eye button in the field
shows or hides the value being typed.

**Request parameters** are added after Speakr's own request parameters, so a field with
the same name replaces the built-in value, including the GPT-5 settings and the
token limit. The fields are sent unchanged; use only fields that the provider
and model accept. Invalid JSON, an array or another non-object value is refused
before saving.

**Force GPT-5 request options** sends `reasoning_effort` and `verbosity` and
uses `max_completion_tokens` even when the model name does not start with
`gpt-5` or the base URL is not `api.openai.com`. Without the checkbox, Speakr
does this automatically only for a `gpt-5*` model name on `api.openai.com`,
unless `GPT5_FORCE_MODE` is set and the `text` role uses its environment
configuration. Force it for Azure AI
Foundry and other gateways. **Reasoning effort** and **Verbosity** default to
`medium` and are sent only while GPT-5 request options are in effect.

### Assign a Model to a Role

Each role has a select, a badge and, while a profile is assigned, a **Use the
environment** button. Choose a profile in the select to assign it; choose
**Environment configuration** or use the button to return the role to its
environment variables. The change is saved immediately and a message confirms
it.

Delete a model with **Delete model** only while no role uses it. If a role is
assigned, the deletion is refused and the message names the roles; reassign them
first. The select offers only models that are in the list.

### Changes Apply Without a Restart

Saving a model or an assignment takes effect with the next model request. There
is no restart and no container rebuild. Speakr reads the document once per
request or job, and again after a change, and clears its cached clients when
the configuration changes.

This applies to the panel only. Changes to `.env` still need a restart, because
the file is read at startup.

### Audit Events

Every change made in the panel writes an audit event. The full list is in
[Audit log](audit-log.md#administration).

| Event | Recorded when |
| --- | --- |
| `admin.llm_model.created` | A model was added |
| `admin.llm_model.changed` | A field of a model changed |
| `admin.llm_model.deleted` | An unassigned model was deleted |
| `admin.llm_role.assigned` | A role was assigned a model |
| `admin.llm_role.reverted` | A role was returned to the environment |

Rows carry the model id and the names of the changed fields, or the role and the
previous model id. They never carry labels, API keys or field values.

### Troubleshooting the Panel

**Discovery or test fails.** The panel reports one of these reasons:

- **HTTP status**: the provider answered an error for `{base_url}/models`. Check
  the URL, the key and the provider's model list.
- **Did not answer in time**: the provider did not respond within 20 seconds.
  Check that the service is running and reachable.
- **Could not reach the provider**: the URL must be reachable from the Speakr
  server, not only from your browser. Check the host, port and the `/v1` suffix.
- **Unexpected answer**: the route must return an OpenAI-compatible JSON object
  with a `data` list. Without one, type the model name.

A test of an edited profile uses the saved key unless you tick **Remove the
stored API key** or change the base URL. A test does not save changes.

**The key field is empty.** A stored key is never sent to the browser, so the
field stays empty on edit; `********` as its placeholder means a key is stored.
Leave the field empty to keep the key, or tick **Remove the stored API key**
and save to clear it. A key of only `***`, the mask of the API answers, is
treated as masked and does not replace a stored key.

**A model cannot be deleted.** A role still uses the model. The message names
the roles; assign them another profile or the environment, then delete the
model.

**A role shows Not configured.** The role has no profile and no usable
environment configuration. For `text`, set `TEXT_MODEL_NAME` together with
`TEXT_MODEL_API_KEY` or `TEXT_MODEL_BASE_URL`; a key or an explicit base URL is
what marks the role as configured. Chat and translation inherit the text role
when they have no own configuration, so they are not configured only when the
text role is not either. Alternatively, assign a profile to the role.

## Model Selection Guidelines

### For Summaries

The model you choose significantly impacts summary quality:

- **GPT-4 or better**: Produces nuanced, context-aware summaries with excellent understanding of complex topics
- **GPT-5-mini**: Excellent balance of quality and cost for most summarization needs
- **GPT-3.5/4o-mini**: Budget-friendly option, suitable for straightforward content
- **Claude models**: Strong performance on structured content and technical material

### For Chat

Chat features benefit from more capable models:

- **GPT-5**: Best for complex multi-turn conversations and detailed analysis
- **GPT-5-mini**: Recommended for most chat use cases
- **Claude**: Excellent for technical discussions and code-related queries

### Cost Optimization

To reduce costs while maintaining quality:

1. **Use smaller models for simple tasks**: `gpt-5-nano` or `gpt-4o-mini` handle straightforward summaries well
2. **Adjust GPT-5 reasoning effort**: Use `minimal` or `low` for quick tasks
3. **Set token limits**: Configure `SUMMARY_MAX_TOKENS` and `CHAT_MAX_TOKENS` in your `.env`
4. **Use OpenRouter**: Often provides better rates than direct API access

### Testing Configuration

After changing model configuration:

1. Restart the Speakr container
2. Create a test recording
3. Review the generated summary and title
4. Test the chat feature
5. Monitor logs for any errors or warnings

## Provider-Specific Request Parameters

Reasoning ("thinking") is controlled differently by each provider, and some models think by default, which makes summaries, titles and translations slower and more expensive. `TEXT_MODEL_EXTRA_BODY` holds a JSON object whose fields are added to every request to the text model. `CHAT_MODEL_EXTRA_BODY` is the same setting for a separately configured chat model, and `TRANSLATION_MODEL_EXTRA_BODY` for a separately configured translation model.

```bash
# Turn off thinking for a Qwen3 model on vLLM, SGLang or llama.cpp
TEXT_MODEL_EXTRA_BODY={"chat_template_kwargs": {"enable_thinking": false}}
```

The fields are sent unchanged, so they must be ones your provider and model accept:

| Provider | Example |
|----------|---------|
| OpenRouter, any reasoning model | `{"reasoning": {"effort": "low"}}`, or `{"reasoning": {"enabled": false}}` to turn reasoning off |
| OpenAI (o-series, GPT-5) | `{"reasoning_effort": "minimal"}` |
| TrustedRouter, models that list the value under `reasoning_effort` | `{"reasoning_effort": "low"}` |
| vLLM, SGLang or llama.cpp, Qwen3 and similar models | `{"chat_template_kwargs": {"enable_thinking": false}}` |
| vLLM, gpt-oss | `{"reasoning_effort": "low"}` |

The name of the `chat_template_kwargs` field depends on the model's chat template and is given on the model card.

- The fields are added after Speakr's own parameters and replace any with the same name, including the GPT-5 settings and `max_tokens`.
- When chat or translation uses the text model, `TEXT_MODEL_EXTRA_BODY` applies to it as well. A separately configured chat or translation model does not inherit it.
- In `.env`, the JSON is written without surrounding quotes.
- If the value is not a JSON object, requests to that model fail with an error that names the variable.
- When a provider rejects a request, the log lists the fields added by this setting. Some servers ignore fields they do not recognise, so compare response times or token counts before and after a change to confirm its effect.
- Reasoning tokens are counted as completion tokens in the token statistics. The reasoning text is not stored with summaries, titles or chat answers.

## Environment Variables Reference

```bash
# Required: API endpoint
TEXT_MODEL_BASE_URL=https://api.openai.com/v1

# API key (can be left out for a local server without authentication)
TEXT_MODEL_API_KEY=your_api_key_here

# Required: Model identifier
TEXT_MODEL_NAME=gpt-5-mini

# Optional: Maximum tokens for summaries (default: 3000)
SUMMARY_MAX_TOKENS=8000

# Optional: Maximum tokens for chat responses (default: 2000)
CHAT_MAX_TOKENS=2000

# Optional: Maximum tokens for AI title generation (default: 5000)
# Bump for reasoning models (o1, Kimi 2.5, etc.) that consume budget on hidden thinking tokens
TITLE_MAX_TOKENS=200

# Optional: Maximum tokens for event extraction from transcripts (default: 3000)
EVENT_MAX_TOKENS=4000

# Optional: Prefix-cache-friendly title/summary prompts (default: false). See below.
PREFIX_CACHE_OPTIMIZED_PROMPTS=false
# Optional: cache breakpoints for Anthropic models (default: false). See below.
TEXT_MODEL_CACHE_BREAKPOINTS=false

# GPT-5 specific (only used with GPT-5 models and OpenAI API)
GPT5_REASONING_EFFORT=medium  # minimal, low, medium, high
GPT5_VERBOSITY=medium          # low, medium, high

# Chat model configuration (optional - falls back to TEXT_MODEL_* if not set)
CHAT_MODEL_API_KEY=your_chat_api_key
CHAT_MODEL_BASE_URL=https://openrouter.ai/api/v1
CHAT_MODEL_NAME=openai/gpt-4o

# Chat-specific GPT-5 settings (optional - falls back to GPT5_* if not set)
CHAT_GPT5_REASONING_EFFORT=medium  # minimal, low, medium, high
CHAT_GPT5_VERBOSITY=medium          # low, medium, high

# Translation model configuration (optional - falls back to TEXT_MODEL_* if not set)
TRANSLATION_MODEL_API_KEY=your_translation_api_key
TRANSLATION_MODEL_BASE_URL=https://openrouter.ai/api/v1
TRANSLATION_MODEL_NAME=openai/gpt-4o-mini

# Optional: force GPT-5 parameter handling for a separately configured
# translation model (not inherited from GPT5_FORCE_MODE)
# TRANSLATION_GPT5_FORCE_MODE=true

# Provider-specific request parameters, a JSON object (optional)
# See Provider-Specific Request Parameters above
TEXT_MODEL_EXTRA_BODY={"reasoning": {"effort": "low"}}
CHAT_MODEL_EXTRA_BODY={"reasoning": {"effort": "low"}}
TRANSLATION_MODEL_EXTRA_BODY={"reasoning": {"effort": "low"}}
```

Not every model applies each reasoning field. With some models on OpenRouter, the effort level and the reasoning token limit are ignored, and only `{"reasoning": {"enabled": false}}` changes the amount of reasoning. After a change, check the reasoning token count of a few summary calls in your provider's request log.

## Prefix-Cache-Friendly Prompts (`PREFIX_CACHE_OPTIMIZED_PROMPTS`)

**Default: `false`. Opt-in.**

For each recording, Speakr makes two LLM calls over the same transcript
back-to-back: title generation, then summary generation. By default these two
calls use different system messages and different text before the transcript, so
they share no common prefix.

Self-hosted, OpenAI-compatible inference servers that implement **Automatic
Prefix Caching** — vLLM (APC), llama.cpp / Ollama (KV reuse), SGLang
(RadixAttention), TGI — can skip recomputing a prompt's KV cache when a new
request shares a prefix with a recent one. Because the title and summary prompts
don't share a prefix today, the expensive transcript prefill is computed twice.

When `PREFIX_CACHE_OPTIMIZED_PROMPTS=true`, Speakr rewrites the title and summary
prompts so they use a byte-identical system message and a byte-identical
transcript-first user block, pushing all per-task instructions into the suffix
after the transcript. The backend then prefills the transcript once (on the
title call) and reuses it on the summary call, prefilling only the short
trailing instructions.

**When to enable it:**

- You self-host the text model on a backend with automatic prefix caching, or
  you use a hosted model with prompt caching (OpenAI models cache a shared
  prefix automatically; Anthropic models also need
  `TEXT_MODEL_CACHE_BREAKPOINTS`, described below), and
- Your transcripts are large (long diarized meetings), so the transcript
  dominates the title and summary cost.

**When to leave it off (the default):**

- You want the exact upstream prompt wording. With the flag off, prompts are
  unchanged.

Scope is title + summary only. The flag has no effect on chat, event extraction,
or other calls.

### Enabling prefix caching on your backend

This flag only changes how Speakr *shapes* its prompts so that a shared prefix
exists. The caching itself has to be turned on at the inference server, and it is
off by default on most backends. The settings below are for vLLM; other servers
(llama.cpp / Ollama, SGLang, TGI) have their own equivalents.

- **Turn caching on.** Start vLLM with `--enable-prefix-caching`. Without it,
  the title and summary calls still send a byte-identical transcript prefix, but
  the server recomputes that prefix every time and the flag delivers no benefit.

- **Make the saving visible (optional).** vLLM only reports per-request cache
  hits in the API response when it is *also* started with
  `--enable-prompt-tokens-details`, which defaults to off. With that flag set,
  each response includes `usage.prompt_tokens_details.cached_tokens`, which
  Speakr records and shows in the admin dashboard under **System Statistics →
  Usage and Cost**, in the prompt-cache line below the language-model chart. Without it, caching still works, but the
  dashboard shows zero cache reads because the server never reports them. You can
  confirm caching independently from vLLM's `/metrics` endpoint, which exposes
  `vllm:prefix_cache_hits_total` and `vllm:prompt_tokens_cached_total` regardless
  of this flag.

Example vLLM launch:

```bash
vllm serve <model> \
  --enable-prefix-caching \
  --enable-prompt-tokens-details \
  # ... your other flags (--tensor-parallel-size, --max-model-len, etc.)
```

A note on what to expect: the very first call over a transcript is always a cache
miss and reports zero cached tokens; the saving appears on the second call that
reuses the prefix.

### Cache breakpoints for Anthropic models (`TEXT_MODEL_CACHE_BREAKPOINTS`)

**Default: `false`. Used only together with `PREFIX_CACHE_OPTIMIZED_PROMPTS=true`.**

Anthropic models, called directly or through OpenRouter, cache a prompt only up
to an explicit `cache_control` breakpoint. Without one, the transcript is billed
in full on both the title and the summary call.

```bash
PREFIX_CACHE_OPTIMIZED_PROMPTS=true
TEXT_MODEL_CACHE_BREAKPOINTS=true
```

With both settings on, the user message of the title and summary calls is sent
as two text parts: the shared transcript block, marked with
`"cache_control": {"type": "ephemeral"}`, and the task instructions. The text of
the prompt is unchanged. The title call writes the transcript to the cache, and
the summary call a few seconds later reads it at a tenth of the input price.
Anthropic charges 1.25 times the input price for a cache write, so a call with
no second call within five minutes, such as a summary regenerated on its own,
costs slightly more on its transcript part. Prompts shorter than the model's
minimum cacheable length (about 1,000 to 4,000 tokens, depending on the model)
are not cached.

The cache reads and writes are recorded and shown under **System Statistics →
Usage and Cost**.

Enable this setting only for a provider that accepts a list of text parts in a
message and the `cache_control` field. Through OpenRouter, other models accept
the request and ignore the field. Some local and OpenAI-compatible servers
reject it; with such a server, the title and summary calls fail until the
setting is turned off.

## Per-Upload, Per-Tag, Per-Folder Transcription Models

By default Speakr transcribes with the ASR provider configured through environment variables. An administrator can add more providers, with their own credentials, in **System settings -> Transcription models**, and publish them to users at upload time. Transcription can also be configured in this section alone, with no transcription variable in `.env`: see [Transcription without environment variables](#transcription-without-environment-variables).

When the environment configures a transcription service, the section lists the environment row, built from `TRANSCRIPTION_CONNECTOR`, `TRANSCRIPTION_BASE_URL` (or `ASR_BASE_URL`), `TRANSCRIPTION_API_KEY` (or `ASR_API_KEY`) and `TRANSCRIPTION_MODEL`. **Add model** opens the form for one connector: a label, the connector, the fields that connector needs, and its options under **Advanced**. **Test connection** makes a real request to the provider, and **Discover models** lists what the provider reports from its OpenAI-compatible `/v1/models` endpoint. **Import from environment** stores the environment row as an entry.

For connectors that use `TRANSCRIPTION_API_KEY`, the key can also be given in a mounted read-only file: `TRANSCRIPTION_API_KEY_FILE` is set to the path of the file inside the container, for example `/run/secrets/transcription_api_key`, and `TRANSCRIPTION_API_KEY` is left unset or empty, since a non-empty value takes precedence. `ASR_API_KEY`, `TENCENT_SECRET_KEY` and the keys of the text, chat and translation models have the same file form; the rules and the full list are under [Secrets from files](system-settings.md#secrets-from-files). The container is to be recreated after a mounted key is rotated, so that the active connector gets the new value. A key file of the environment is not used for a separately configured model with a key of its own.

Every entry has a label, a connector, a configuration and a **Visible to users** switch. The label is suggested from the connector and the model (for example `whisper-asr:small`) and can be replaced with anything clearer; the suggestion only applies while the label is untouched, and a label left ending in `:` gets the model appended on save. Because each entry carries its own credentials and connector, one installation can offer an OpenAI model and a local WhisperX model side by side, and the dropdown switches provider, not only the model name.

Credentials are write-only. The table shows `********` when an entry stores a key and **No key** when it stores none. On edit the key field is empty, with `********` as its placeholder when a key is stored: leave it empty to keep the key while the base URL or endpoint does not change, type a new key to replace it, or tick **Remove the stored key**. Changing the address requires the key again, or **Remove the stored key** to save the entry without one. Every schema field marked write-only follows the same rule, Tencent's `secret_key` included. The environment row is masked the same way. An entry taken from the environment (by the upgrade, by **Import from environment**, or by saving the environment row without typing a key) stores no copy of the key: it reads the environment's key when it runs, so a rotated `TRANSCRIPTION_API_KEY`, `ASR_API_KEY` or Tencent secret reaches it. Typing a key of its own, removing the key, or changing the address or the connector ends that link. The key of the WhisperX / ASR endpoint connector is optional: see [API Key](whisperx-setup.md#api-key).

One entry can be marked **Default**. With no marked default the environment is used; the first entry is never picked implicitly. The default entry cannot be hidden, and deleting it leaves the environment as the default.

### Transcription without environment variables

Transcription can be configured entirely in this section. `TRANSCRIPTION_API_KEY`, `ASR_BASE_URL` and the other transcription variables are optional in `.env`.

- **A new installation.** Start Speakr without transcription variables, sign in as an administrator, add a model under **System settings -> Transcription models** and mark it **Default**. No restart is needed.
- **An existing installation.** Save a default entry with its own credentials, verify it with **Test connection**, then remove the transcription variables from `.env` and recreate the container. An entry taken from the environment (by the upgrade, by **Import from environment**, or by saving the environment row without typing a key) stores no copy of the key, so it needs the key to remain in the environment, or a key of its own typed into the form.

Recordings without a chosen model, the upload form, the size and conversion rules for uploads, incognito mode, the check of voice embeddings and the API all read the same default: the entry marked **Default**, else the environment.

When no entry is marked **Default** and the environment configures no transcription service, Speakr starts and logs one error (`No default transcription model is configured ...`). The administration page shows a notice above its tabs, and the list has no environment row. A recording without a chosen model then fails with the message "No default transcription model is configured. An administrator can set one in Admin > System settings > Transcription models." A model chosen at upload, or by a tag or a folder, is still used. Marking a default ends this state without a restart, and the failed recordings can be reprocessed.

The same holds for a partly set environment, for example `USE_ASR_ENDPOINT=true` without `ASR_BASE_URL`, or a `TRANSCRIPTION_CONNECTOR` that names no connector: Speakr starts, the log names the cause, and a default entry is used when one is marked. A key file (`TRANSCRIPTION_API_KEY_FILE`, `ASR_API_KEY_FILE`) that is set and gives no key still stops the start, as described under [Secrets from files](system-settings.md#secrets-from-files).

A default entry that cannot be built (for example an entry that lost its key) is never replaced by the environment: recordings fail with an error that names the entry, in the log at startup as well.

!!! note "Environment entries"
    The environment row itself is not an entry. Editing it copies its connector and configuration into a new entry with the label prefilled; the new entry keeps using the environment's key unless another key is typed. A stored entry whose configuration is the environment's can also be addressed as `env:<connector>:<model>`, which resolves to the environment credentials with that model.

When the table has a visible entry, a "Transcription model" dropdown appears in the upload form's Advanced ASR Options and in the reprocess modal. Tags and folders also gain a "Default transcription model" field in their edit forms, listing the same visible entries. Hidden entries stay configured and still resolve for recordings already queued with their id, but they are not offered in any dropdown, and a new upload, reprocess, tag or folder default or API request that names a hidden entry is ignored, as is any model name that is not the model of a visible entry or of the environment. With no entry configured, any model name is accepted, as in earlier releases.

Resolution order at upload time:

1. Per-upload selection (Advanced ASR Options dropdown)
2. First tag's `default_transcription_model`
3. Folder's `default_transcription_model`
4. The entry marked as default by an administrator
5. The environment: `TRANSCRIPTION_MODEL` with the environment connector. For the `asr_endpoint` connector the environment model is whatever the ASR service loads; Speakr sends no `model` parameter unless one is selected.

A selection is carried as the id of the entry. A plain model name such as `whisper-1` keeps its earlier meaning: the environment connector with that model as an override, which guards against stale browser caches sending ids that no longer exist. An `env:` id pins the environment connector with a specific model. The same resolution applies to reprocessing, bulk reprocessing, API v1, watch folders, incognito mode and the startup voice embedding check.

The override is propagated to the connector via the `model` field on `TranscriptionRequest`. Connectors that key on a model name (OpenAI Whisper / Transcribe, Mistral, VibeVoice) honor it directly. The `asr_endpoint` connector forwards the override as a `model=` query parameter; the [whisperx-asr-service](https://github.com/murtaza-nasir/whisperx-asr-service) fork uses it to switch the loaded Whisper model on demand, while the upstream `ahmetoner/whisper-asr-webservice` ignores unknown query parameters, so the override is safe in either case.

!!! note "audio.cpp servers"
    The **audio.cpp server** connector is used with the `audiocpp_server` of [audio.cpp](https://github.com/0xShug0/audio.cpp). The server address and a **Model name** are required; the model name is the `id` of a transcription model in the server's config. With **Discover models**, the ids listed at `/v1/models` of the server are shown, transcription and speech models alike. The **API key** is optional: audio.cpp has no authentication of its own, but a proxy in front of it (LocalAI, llama-swap) may check a key. When a key is set, it is sent as a Bearer token with transcription and model discovery requests. Each recording is sent as mono 16 kHz WAV to `/v1/audio/transcriptions/details` with the selected language. When the model assigns speaker labels (VibeVoice ASR, Nemotron 3 Diarization), the speaker turns are stored with the speakers `SPEAKER_00`, `SPEAKER_01` and so on; otherwise, the transcript is stored as plain text. When **Model assigns speaker labels** is turned on, the speaker options are shown in the upload form; no diarization or speaker count option is accepted by audio.cpp. With **Longest audio per request**, longer recordings are split into chunks for a model with a duration limit; at 0, every recording is sent whole. In the environment, set `TRANSCRIPTION_CONNECTOR=audiocpp` with `TRANSCRIPTION_BASE_URL`, `TRANSCRIPTION_MODEL`, and optionally `TRANSCRIPTION_API_KEY`, `ASR_DIARIZE`, `ASR_TIMEOUT` and `AUDIOCPP_MAX_DURATION_SECONDS`.

Labels are shown verbatim, in every UI language. Model identifiers are brand names (Whisper, GPT-4o, VibeVoice) and are not translated; write the label in the language your users read.

The Docker/`.env` list from earlier releases, `TRANSCRIPTION_MODELS_AVAILABLE` with `TRANSCRIPTION_MODEL_LABELS`, is no longer the way to publish models: the table in the admin settings replaces it. On first start, an installation that still sets those variables, or that has a visible list in the admin settings, gets those models migrated once into visible entries that keep their models and labels and use the environment's key. A saved default model stays the default, as an entry when it is not the environment model, and the environment model becomes an entry of its own when another model is the default, so every model users could pick before stays selectable. When the environment provider cannot be read at that first start, nothing is stored and the next start tries again. The environment row is always listed as the fallback.

### OpenRouter with speaker labels

Endpoints with an OpenAI-style `/audio/transcriptions` API, such as OpenRouter, are configured with the **OpenAI Whisper** connector. Speaker labels are an option of the entry and are off by default.

1. Under **System settings -> Transcription models**, add a model with the **OpenAI Whisper** connector.
2. Set **Base URL** to `https://openrouter.ai/api/v1` and enter the OpenRouter API key.
3. Set **Model name** to the id of a transcription model at OpenRouter. With **Discover models**, the transcription models of OpenRouter are listed.
4. For a model that returns speaker labels, turn on **Diarize by default** under the advanced fields. For any other model, such as `openai/whisper-large-v3`, leave the option off.

With the option on, a transcription with speaker labels is requested with `diarize=true` and `response_format=verbose_json`. Speakers are read from the segments of the answer, or from its words when only the words have a speaker, and are stored as `SPEAKER_00`, `SPEAKER_01` and so on.

Support depends on the model and on the provider that serves the request at OpenRouter. Some models return a speaker for every segment, some only for every word, and some return none; an answer without speakers is stored as plain text. When a model does not accept `diarize`, the request is refused by the endpoint and is repeated once without speaker labels: the recording is transcribed as plain text, and a warning is logged. Later recordings of that model are sent without the field until the next restart. The result for a model can be checked with a short test recording of two voices.

The other options of the entry:

| Field | Default | Meaning |
|---|---|---|
| **Send hotwords as keyterms** | off | Hotwords are sent as `keyterms[]` form fields and are left out of the prompt. For endpoints that accept keyterms, OpenRouter included. |
| **Largest file per request (MB)** | 25 | Recordings above this size are split into chunks. OpenRouter accepts uploads of up to 25 MB. |
| **Request timeout (seconds)** | empty | An empty field keeps the timeout of the OpenAI SDK (600 seconds). |

These options are settings of a saved entry; no environment variable sets them. An entry without them sends the same request as before. When a recording is split into chunks, the speakers are numbered again in each chunk, as described under [Speaker labels across audio chunks](#speaker-labels-across-audio-chunks).

### TrustedRouter transcription models

The transcription models of [TrustedRouter](https://trustedrouter.com/docs?utm_source=speakr#transcription) are configured with the same connector and the same options: set **Base URL** to `https://api.trustedrouter.com/v1`, enter the TrustedRouter API key, and choose a model with **Discover models**.

Recordings are prepared for the limits of its transcription API: other formats than MP3 and 16-bit WAV are converted, and recordings are split into chunks of up to four minutes and 7 MB. A lower **Largest file per request (MB)** is respected, a higher one has no effect. `google/chirp-3` accepts up to 59 seconds of mono audio per request, so it is suitable for short recordings only.

- For speaker labels, turn on **Diarize by default** with a model that lists `diarize` in its `supported_parameters`, for example `mistralai/voxtral-mini-transcribe-3`. The fields of each model are in the [public list](https://api.trustedrouter.com/v1/models?output_modalities=transcription).
- Turn on **Send hotwords as keyterms** for models that list `keyterms`. Hotwords, a language or a prompt are refused by models that do not list `keyterms`, `language` or `prompt`.

In the environment:

```bash
TRANSCRIPTION_BASE_URL=https://api.trustedrouter.com/v1
TRANSCRIPTION_API_KEY=your_trustedrouter_api_key
TRANSCRIPTION_MODEL=openai/whisper-large-v3-turbo
```

## Configurable Embedding Model

Ask Ambrose (semantic search) uses [sentence-transformers](https://www.sbert.net/) to embed transcript chunks locally by default. The default model is `all-MiniLM-L6-v2` (384-dim vectors), which is fast, small, and sufficient for most use cases.

To use a different local model, set:

```bash
EMBEDDING_MODEL=all-mpnet-base-v2          # 768-dim, higher quality
# or
EMBEDDING_MODEL=multi-qa-MiniLM-L6-cos-v1  # tuned for question-answering
```

Any sentence-transformers compatible model name works.

### Remote (API-based) Embeddings

If you would rather offload embeddings to an OpenAI-compatible HTTP endpoint (vLLM, OpenRouter, OpenAI, Together, or any other compatible provider), set `EMBEDDING_BASE_URL` and Speakr switches to API mode. The same `EMBEDDING_MODEL` env var becomes the model identifier sent in each request.

```bash
# OpenAI directly
EMBEDDING_BASE_URL=https://api.openai.com/v1
EMBEDDING_API_KEY=sk-...
EMBEDDING_MODEL=text-embedding-3-small
EMBEDDING_DIMENSIONS=768   # optional, only honoured by providers that support output-dim trimming
```

```bash
# Self-hosted vLLM serving an embedding model
EMBEDDING_BASE_URL=http://vllm-host:8000/v1
EMBEDDING_API_KEY=not-needed
EMBEDDING_MODEL=BAAI/bge-large-en-v1.5
```

```bash
# OpenRouter
EMBEDDING_BASE_URL=https://openrouter.ai/api/v1
EMBEDDING_API_KEY=sk-or-...
EMBEDDING_MODEL=openai/text-embedding-3-large
```

```bash
# TrustedRouter (model IDs: https://api.trustedrouter.com/v1/models?output_modalities=embeddings)
EMBEDDING_BASE_URL=https://api.trustedrouter.com/v1
EMBEDDING_API_KEY=your_trustedrouter_api_key
EMBEDDING_MODEL=qwen/qwen3-embedding-8b
```

For Voyage AI's official endpoint, use:

```env
ENABLE_INQUIRE_MODE=true
EMBEDDING_BASE_URL=https://api.voyageai.com/v1
EMBEDDING_API_KEY=your-voyage-api-key
EMBEDDING_MODEL=voyage-4-lite
# EMBEDDING_DIMENSIONS=1024  # optional; must be supported by the model
```

When `EMBEDDING_BASE_URL` points at `api.voyageai.com`, requests are sent in
Voyage's format: `EMBEDDING_DIMENSIONS` is sent as `output_dimension`, recording
chunks are sent with `input_type=document` and searches with `input_type=query`.
Requests to any other host, including a proxy for Voyage, keep the
OpenAI-compatible format. No Voyage SDK or local model is required. Meeting text
and search queries are sent to Voyage for embedding. If Voyage refuses the
configured dimension, indexing fails and searches use text search until the
setting is corrected.

When the embeddings endpoint fails after its retries, Speakr skips it for a
cooldown and searches use keyword matching in the meantime. The answer in
Inquire and Ask Ambrose then shows a short notice, and `POST
/api/inquire/search` returns `"search_mode": "keyword"` with keyword scores in
`keyword_score` in place of `similarity`. The log has a warning for each skipped
call. The settings:

```bash
EMBEDDING_API_MAX_RETRIES=3          # attempts per embeddings request
EMBEDDING_API_BACKOFF_SECONDS=1.5    # base delay between attempts
EMBEDDING_API_COOLDOWN_SECONDS=30    # seconds without calls after the last attempt fails
EMBEDDING_API_BATCH_SIZE=96          # inputs per request
```

The cooldown applies to each worker process on its own. A provider that is back
is used again when the cooldown of that process has ended.

After changing embedding providers, models, or dimensions, use **Admin →
Vector Store → Re-embed all recordings** to rebuild existing vectors. Audio does
not need to be transcribed again.

API mode does not require sentence-transformers to be installed, so the lightweight Docker image (`learnedmachine/speakr:lite`) can now run full semantic search by combining `EMBEDDING_BASE_URL` with any compatible provider. The lite image already ships `openai` and `numpy`, so no further dependencies are needed.

### Compatibility Note

The active embedding identifier (provider plus model) is recorded in `system_setting` on first startup. If you later change `EMBEDDING_MODEL` or `EMBEDDING_BASE_URL`, Speakr logs a warning at startup and Ask Ambrose will return wrong results until you reprocess affected recordings, because chunks embedded with the previous configuration occupy a different vector space. To rebuild embeddings after a change, use **Re-Embed All** in Admin → Vector Store, which re-embeds every completed recording through the new configuration.

## Speaker labels across audio chunks

The diarization models of the OpenAI Transcribe and Azure OpenAI connectors accept known speaker references. For these models, up to four short voice clips from the first chunk are sent with the later chunks. A clip is taken from an interval in which only that speaker is labelled as talking. Short turns can be joined across a pause of less than a second. A clip ends at an interruption, at an unknown speaker and at overlapping speech. A speaker without a suitable clip is left out of the references. The clips are a hint for the transcription service; the speaker labels of the chunks are matched as described below.

When a recording is split into chunks, the speakers can be numbered again from the start in each chunk by the transcription service. If speaker embeddings are returned with each chunk, the voices are compared across the chunks of that recording, and a speaker keeps the label given in an earlier chunk. For a compatible WhisperX endpoint, set `ASR_ENABLE_CHUNKING=true`, `ASR_DIARIZE=true` and `ASR_RETURN_SPEAKER_EMBEDDINGS=true`.

A voice keeps its earlier label when its cosine similarity to that label reaches the match threshold and exceeds the next best match by more than 0.05. The threshold is the calibrated threshold of the voice profiles for the embedding model in use, and never less than 0.70. Each earlier label can be used once per chunk. A label with less than 15 seconds of speech in a chunk (`VOICE_PROFILE_MIN_SPEECH_SECONDS`) is not compared, and labels with missing, invalid or ambiguous embeddings are given separate numbers. Only the service's response is used, and no extra requests are made.

For both chunk matching and voice profiles, overlapping turns of the same speaker count once toward the speech minimum. For example, turns from 0 to 9 seconds and from 2 to 11 seconds cover 11 seconds. Two different speakers can each get credit for the same time.

Two people who were given one label by a wrong match cannot be separated afterwards. If that happens, turn off `match_speakers_across_chunks` in System Settings, or set `MATCH_SPEAKERS_ACROSS_CHUNKS=false` in `.env`, and reprocess the recording. With the setting off, the speakers of each chunk are numbered separately and no speaker embeddings are stored for a chunked recording.

### Optional local speaker embeddings

Some transcription services label who spoke when and return no voice embeddings. For recordings of such a service, the embeddings can be computed on the Speakr server by a local speaker model (CAM++, run on the CPU through the `sherpa-onnx` package). The local embeddings are used in the same two places as the embeddings of a transcription service: the speakers of a chunked recording are matched across its chunks, and voice profiles are built for name suggestions and automatic speaker labelling.

The package and the model file are part of the published images, in both variants. The option is off until an administrator turns it on. Once it is on, it applies to the recordings of **all users** of the instance. See [Privacy](#privacy-of-local-speaker-embeddings) before turning it on.

#### Setup

Turn on `local_speaker_embeddings` in **Admin → System settings**. No build, no file and no variable is needed. The change applies to the next recording, without a restart. `LOCAL_SPEAKER_EMBEDDINGS=true` in `.env` has the same effect while no value is saved on the settings page.

A line under the setting states what applies:

| Line under the setting | Meaning |
|---|---|
| Off | The default. No embedding is computed on the server. |
| Active | Embeddings are computed for new recordings. |
| Not used | The default transcription model returns voice embeddings itself, as the WhisperX service does. The local model is not used for its recordings, so the switch has no effect for them. |
| No model file was found at the path | The file of the image is missing, or `LOCAL_SPEAKER_EMBEDDING_MODEL` names a path without a file. |
| The file is not the expected model | The SHA-256 of the file differs from the expected value. |
| The model file could not be loaded | The file is the expected one and was refused by the package. |
| The speaker model package is not installed | An installation without the published image, see below. |

The last four lines are not expected with a published image. The package and the model file are checked once per process, before any audio is read. A cause is written to the log once, and the transcript of each recording is stored without embeddings.

The model is the 16 kHz CAM++ model `speech_campplus_sv_zh_en_16k-common_advanced` of the [3D-Speaker](https://github.com/modelscope/3D-Speaker) project (Apache License 2.0), as an ONNX file from the [sherpa-onnx model release](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models). In the image, the file is in `/opt/speakr/models/` with its notice (`NOTICE`) and the text of the license (`LICENSE`). The notice is also the file `licenses/speaker-model.NOTICE` of the repository, and the model is listed in [Third-party notices](../third-party-software.md). No other model is accepted: the SHA-256 of the file is checked before the model is loaded, and the expected value is `53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b`.

`LOCAL_SPEAKER_EMBEDDING_MODEL` is an optional override: the path of another copy of the same file. It is needed for an installation without Docker, where the package is installed into the Speakr environment with `pip install --require-hashes --no-deps -r requirements-voice.lock` and the model file is downloaded from the release above.

#### What is computed

The embeddings are computed after transcription, for a diarized recording whose result has no embeddings from the transcription service. No request is made to another service, no audio clip is written to disk, and no model is downloaded at startup. A recording in incognito mode is skipped. In a chunked recording, the local embeddings are computed only when no chunk has embeddings from the service, and only while `match_speakers_across_chunks` is on.

For each speaker label, the audio is taken from the intervals in which only that speaker is labelled as talking, by the rule of the reference clips above: overlapping speech is cut off a turn, and an unknown speaker ends an interval. Consecutive turns of one speaker are joined across a pause of less than a second. The longest intervals are used first, up to 24 seconds of audio per label. A label with less speech alone than the speech minimum (`VOICE_PROFILE_MIN_SPEECH_SECONDS`, 15 seconds by default and at least 2 seconds) gets no embedding, so a minimum above 24 seconds turns the embeddings off for every label. At most 32 labels per file or chunk get an embedding, those with the most speech first. A segment without usable times is skipped, and a clip that cannot be decoded is left out. The transcript is stored in every case.

While the embeddings are computed, the job shows "computing voice embeddings". In a test on a 16-core server CPU, the computation took between 1 and 6 seconds for recordings of 6 to 49 minutes with two to nine speakers.

#### Voice profiles and automatic labelling

The local embeddings have an embedding space of their own. An embedding of a transcription service is never compared with a local one, also when both have 192 dimensions. The voice profiles built with a transcription service therefore do not name speakers in recordings with local embeddings. A profile in the local space starts when a speaker is named in such a recording.

On an instance whose transcription service returns no embeddings, the local space is the space in use from the first recording with local embeddings on, also while the option is turned off later: its samples are the ones counted on the **Speakers** tab of the account page, and the voice identification API compares within it. In **Admin → System statistics**, the space is listed as **Local model (CAM++)** under **Voice embedding compatibility**.

With automatic speaker labelling on, the voices of a recording with local embeddings are compared with the voice profiles first. A speaker without a voice match is then labelled from the conversation by the language model, as in a recording without embeddings. Only a voice match adds a sample to a voice profile.

#### Expected accuracy

Matching within one recording works well. In a test on four recordings that were cut into two chunks, the 13 voices with an embedding in both chunks all kept their label, and no two people received one label. A voice with less than the speech minimum alone in the first chunk received a new label in the second chunk (4 voices).

Recognition of a known person across recordings is weaker than with the embeddings of the WhisperX service. In a test on 23 recordings, 17 of 20 known speakers were suggested with local embeddings, against 20 of 20 with the embeddings of the WhisperX service. A speaker who was not suggested is named by hand, which adds a sample to the profile.

#### Privacy of local speaker embeddings

A voice embedding is biometric data, which is the reason for the default of off: after an update of Speakr, nothing new is computed. With the option active, an embedding is computed for the speakers of every user's new diarized recordings. There is no choice per user or per recording other than incognito mode. The embeddings are stored in the Speakr database: per recording with the transcript, and per named person as the voice samples of that person's profile. They are part of every database backup. Consent, retention and backups are to be reviewed before the option is turned on.

To stop the computation, turn off `local_speaker_embeddings` in System settings. The change applies to the next recording, without a restart. The embeddings of existing recordings and the voice profiles are kept, and the samples of a person are still counted as that person's own on the **Speakers** tab of the account page. The samples of a person are removed on that tab, and the embeddings of a recording are removed when the recording is transcribed again with the option off.

## Mistral Voxtral Chunking

Voxtral handles up to 3 hours per request natively, but the cloud API can time out near that limit on long meeting recordings. To opt into app-side chunking for the Mistral connector:

```bash
TRANSCRIPTION_CONNECTOR=mistral
MISTRAL_ENABLE_CHUNKING=true
MISTRAL_MAX_DURATION_SECONDS=7200   # 2 hours; chunks at 80% of this
```

Diarization across chunks: Mistral doesn't return voice embeddings, so speakers are remapped per chunk (`SPEAKER_00` in chunk 1 ≠ `SPEAKER_00` in chunk 2). If you need consistent speaker identity across an entire long recording, use `gpt-4o-transcribe-diarize` (uses known-speaker references) or `whisperx-asr-service` with embeddings enabled.

With [local speaker embeddings](#optional-local-speaker-embeddings) active, the speakers of a chunked Mistral recording are matched across its chunks by the embeddings computed on the Speakr server.

## Troubleshooting

### Model Not Responding

Check logs for authentication errors:
```bash
docker compose logs -f app | grep "LLM"
```

Common issues:

- Invalid API key
- Model name not available on your plan
- Rate limits exceeded
- Insufficient credits

### Poor Summary Quality

Try these adjustments:

- Upgrade to a more capable model
- Increase `SUMMARY_MAX_TOKENS`
- Review and refine [custom prompts](prompts.md)
- For GPT-5: increase reasoning effort to `medium` or `high`

### High Costs

Reduce costs with:

- Switch to smaller models (`gpt-5-nano`, `gpt-4o-mini`)
- Lower token limits
- For GPT-5: reduce reasoning effort to `minimal` or `low`
- Use OpenRouter for better rates

## Additional Resources

- [OpenAI GPT-5 Documentation](https://platform.openai.com/docs/guides/latest-model)
- [OpenAI Chat Completions API](https://platform.openai.com/docs/api-reference/chat)
- [OpenRouter Documentation](https://openrouter.ai/docs)
- [Custom Prompts Guide](prompts.md)
- [System Settings](system-settings.md)

---

Next: [Default Prompts](prompts.md) | Back to [Admin Guide](index.md)
