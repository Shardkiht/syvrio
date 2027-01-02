"""Syvrio 共用的异常类型与错误码。

用户可触达路径中，Syvrio 主动抛出的异常均继承 SyvrioError。
同时保留原有基类，使现有的 except ValueError 和 except RuntimeError 等处理继续有效。
边界层捕获 SyvrioError，转换为用户可读消息。
其他异常由 except Exception 兜底，先记录原始错误，再转换为退出状态或错误响应。

ErrorCode 集中定义前后端共享的错误码，供业务层、会话层与 HTTP 边界共同引用，
避免错误码字符串散落各处。
"""

from __future__ import annotations


class ErrorMessage:
    """集中管理并复用错误文案；动态内容通过模板参数传入。"""

    ACTION_MUST_BE_CONFIRM_REJECT_OR_CORRECT = "Action must be confirm, reject, or correct."
    ALL_SEARCH_ENGINES_FAILED = "All internal search engines failed: {}"
    ANOTHER_COMMAND_IS_STILL_RUNNING_WAIT_FOR_IT_TO_FINISH = (
        "Another command is still running. Wait for it to finish."
    )
    ANOTHER_OPERATION_IS_STILL_RUNNING_WAIT_FOR_IT_TO_FINISH = (
        "Another operation is still running. Wait for it to finish."
    )
    AN_INFERENCE_ID_IS_REQUIRED_FOR_THIS_ACTION = "An inference ID is required for this action."
    AN_INFERENCE_SOURCE_IS_UNAVAILABLE = "An inference source is unavailable."
    APPLY_MUST_BE_A_BOOLEAN = "apply must be a boolean."
    ARCHIVE_THIS_CONVERSATION_BEFORE_PERMANENTLY_DELETING_IT = (
        "Archive this conversation before permanently deleting it."
    )
    ARCHIVED_SESSIONS_ARE_READ_ONLY = "Archived sessions are read-only."
    TOPIC_NOT_FOUND = "Topic not found."
    BACKUP_DESTINATION_CONFLICTS_WITH_STATUS = (
        "Cannot specify both a destination directory and --status."
    )
    ATTACHMENT_NOT_FOUND_IN_THIS_MESSAGE = "Attachment not found in this message."
    ATTACHMENT_REQUEST_EXCEEDS_THE_BATCH_LIMIT = "Attachment request exceeds the batch limit."
    AT_MOST_PROVIDERS = "at most {} providers"
    AT_MOST_SEARCH_ENGINES = "at most {} search engines"
    A_DIFFERENT_SESSION_IS_SELECTED_REFRESH_FIRST = (
        "A different session is selected. Refresh first."
    )
    A_MANAGED_RESIDENT_IS_REQUIRED = "A managed resident is required."
    A_MEMORY_UPDATE_NEEDS_CONTEXT_OR_STATUS = "A memory update needs context or status."
    A_MESSAGE_EDIT_IS_IN_PROGRESS = "A message edit is in progress."
    A_MESSAGE_IS_BEING_SUBMITTED = "A message is being submitted."
    A_MESSAGE_TARGET_REQUIRES_UNDO_AND_A_SESSION = "A message target requires /undo and a session."
    A_RELATED_MEMORY_ID_CANNOT_BE_EMPTY = "A related memory ID cannot be empty."
    A_REPLY_IS_BEING_GENERATED_STOP_IT_OR_WAIT = "A reply is being generated. Stop it or wait."
    A_RESIDENT_SYVRIO_BACKEND_ALREADY_OWNS_THIS_VAULT = (
        "A resident Syvrio backend already owns this Vault."
    )
    A_SESSION_SOURCE_NEEDS_BOTH_A_SESSION_AND_A_MESSAGE = (
        "A session source needs both a session and a message ID."
    )
    A_SESSION_SOURCE_NEEDS_BOTH_A_SESSION_AND_A_USER = (
        "A session source needs both a session and a user message."
    )
    A_SUBMISSION_ID_REQUIRES_A_REGULAR_DELIVERY_RECEIPT = (
        "A submission ID requires a regular delivery receipt."
    )
    BUSINESS_ERROR_CODE = "Business error code={}"
    CANNOT_INSERT_NOW_ENTER_QUEUES_THE_MESSAGE = "Cannot insert now. Enter queues the message."
    CHECK_THE_MANAGED_UPDATE_CONFIGURATION = "Check the managed update configuration."
    CHECK_THE_MEMORY_TEXT = "Check the memory text."
    CHECK_THE_MEMORY_TEXT_AND_TOPIC = "Check the memory text and topic."
    CHECK_THE_ORDER_OF_THE_FACTS_AND_THEIR_EFFECTIVE_DATES = (
        "Check the order of the facts and their effective dates."
    )
    CHUNK_INDEX_IS_OUTSIDE_THE_CHUNK_RANGE = "chunk_index is outside the chunk range."
    COMBINE_UPDATES_FOR_THE_SAME_MEMORY_ID = "Combine updates for the same memory ID."
    CONFIRM_A_SPECIFIC_STABLE_RELEASE = "Confirm a specific stable release."
    CONFIRM_BEFORE_ADDING_A_MEMORY = "Confirm before adding a memory."
    CONFIGURATION_IS_INVALID = "Configuration is invalid."
    CONFIRM_BEFORE_CHANGING_A_MEMORY = "Confirm before changing a memory."
    CONFIRM_BEFORE_CHANGING_A_TOPIC = "Confirm before changing a topic."
    CONFIRM_BEFORE_MERGING_TOPICS = "Confirm before merging topics."
    CONFIRM_BEFORE_SAVING_SOUL = "Confirm before saving Soul."
    CONFIRM_DELETION_OF_THE_SAVED_API_KEY = "Confirm deletion of the saved API key."
    CONNECTION_TO_THE_RESIDENT_WAS_INTERRUPTED = "Connection to the resident was interrupted."
    CONTEXT_FIELD_ALREADY_HAS_A_VALUE = "Context field {} already has a value."
    CONTEXT_TEXT_CANNOT_BE_EMPTY = "Context text cannot be empty."
    COULD_NOT_DECODE_THE_TEXT_CONVERT_IT_TO_UTF_8 = (
        "Could not decode the text. Convert it to UTF-8 and retry."
    )
    COULD_NOT_MOVE_THE_CONVERSATION_THE_ORIGINAL_WAS_KEPT = (
        "Could not move the conversation. The original was kept."
    )
    COULD_NOT_READ_OR_PARSE_THE_FILE_CHECK_THAT_IT = "Could not read or parse the file. Check that it is not corrupted, encrypted, or missing a parser dependency."
    COULD_NOT_START_A_REQUEST = "Could not start a request."
    CREDENTIALS_CANNOT_BE_STORED_IN_A_PENDING_QUESTION = (
        "Credentials cannot be stored in a pending question."
    )
    CREDENTIALS_CANNOT_BE_STORED_IN_MEMORY_CONTEXT = (
        "Credentials cannot be stored in memory context."
    )
    CREDENTIALS_DETECTED_THE_WRITE_WAS_BLOCKED = "Credentials detected; the write was blocked."
    CROSS_SITE_WRITE_REJECTED = "Cross-site write rejected."
    DELETING_A_SESSION_IS_PERMANENT_CONFIRM_THE_ACTION_FIRST = (
        "Deleting a session is permanent; confirm the action first."
    )
    DELIVERY_COULD_NOT_BE_CONFIRMED_CHECK_THE_CONVERSATION_BEFORE_SENDING = (
        "Delivery could not be confirmed. Check the conversation before sending again."
    )
    DISTILLATION_CURSOR_NO_LONGER_POINTS_AT_THIS_MESSAGE = (
        "Distillation cursor no longer points at this message."
    )
    DOCUMENT_PARSER_IS_NOT_INSTALLED_FOR_DEVELOPMENT_RUN_UV_SYNC = "Document parser is not installed. For development, run uv sync --extra documents; for tool installation, use uv tool install 'syvrio[documents]'."
    EDITED_TEXT_CANNOT_BE_BLANK = "Edited text cannot be blank."
    EDITED_TEXT_REQUIRES_ID = "Edited text requires /{} {} <id>."
    EDITING_A_MESSAGE_REQUIRES_ITS_SESSION = "Editing a message requires its session."
    EDIT_TIMED_OUT_WAITING_FOR_THE_CURRENT_REPLY_TO_STOP = (
        "Timed out waiting for the current reply to stop. Try editing again."
    )
    TIMED_OUT_WAITING_FOR_THE_REPLY_TO_ACCEPT_THE_MESSAGE = (
        "Timed out waiting for the reply to accept the message. Try again."
    )
    ENABLE_AT_LEAST_ONE_WEB_SEARCH_PROVIDER = "Enable at least one web search provider."
    ENABLED_MUST_BE_A_BOOLEAN = "enabled must be a boolean."
    EMBEDDING_CONTAINS_NO_DIMENSIONS_OR_HAS_NON_FINITE_VALUES = (
        "Embedding contains no dimensions or has non-finite values."
    )
    EMBEDDING_DIMENSIONS_DO_NOT_MATCH_THE_EXPECTED_OR_EXISTING_VECTORS = (
        "Embedding dimensions do not match the expected or existing vectors."
    )
    EMBEDDING_SHAPE_OR_COUNT_DOES_NOT_MATCH_THE_INPUT = (
        "Embedding shape or count does not match the input."
    )
    ENTER_1_160_CHARACTERS_AND_REQUEST_1_50_MATCHES = (
        "Enter 1–160 characters and request 1–50 matches."
    )
    ENTER_A_KEYWORD = "Enter a keyword."
    ENTER_A_SESSION_TITLE_OF_1_TO_80_CHARACTERS = "Enter a session title of 1 to 80 characters."
    FACT_DATES_MUST_BE_YYYY_YYYY_MM_OR_YYYY_MM = "Fact dates must be YYYY, YYYY-MM, or YYYY-MM-DD."
    FETCH_URL_CANNOT_BE_EMPTY = "Fetch URL cannot be empty."
    FILE_ADMISSION_REQUIRES_REVIEWED_MEMORY_EVIDENCE = (
        "File admission requires reviewed memory evidence."
    )
    FILE_ADMISSION_REQUIRES_THE_ORIGINAL_CHAT_MESSAGE = (
        "File admission requires the original chat message."
    )
    HAS_AN_INVALID_PORT = "{} has an invalid port."
    EXTRACTED_DOCUMENT_TEXT_EXCEEDS_THE_SUPPORTED_SIZE_LIMIT = (
        "Extracted document text exceeds the supported size limit."
    )
    HOSTNAME_COULD_NOT_BE_RESOLVED = "{} hostname could not be resolved: {}"
    HTTP = "HTTP {}"
    HTTP_401_THE_INSTANCE_REQUIRES_AUTHENTICATION_ONLY_UNAUTHENTICATED_ACCESS_IS = (
        "HTTP 401: the instance requires authentication; only unauthenticated access is supported."
    )
    HTTP_402 = "HTTP 402"
    HTTP_403_ENABLE_JSON_UNDER_SEARCH_FORMATS_IN_THE_SEARXNG = (
        "HTTP 403: enable json under search.formats in the SearXNG settings.yml."
    )
    HTTP_404_CHECK_SEARXNG_BASE_URL_AND_THE_INSTANCE_PATH = (
        "HTTP 404: check searxng_base_url and the instance path."
    )
    HTTP_429 = "HTTP 429"
    INFERENCE_NOT_FOUND = "Inference not found."
    INFERENCE_SOURCE_IDS_CANNOT_BE_EMPTY = "Inference source IDs cannot be empty."
    INFERENCE_TEXT_AND_KIND_MUST_BE_NONEMPTY_AND_FREE_OF = (
        "Inference text and kind must be nonempty and free of credentials."
    )
    INSUFFICIENT_TEMPORARY_STORAGE = "Insufficient temporary storage."
    INVALID_ATTACHMENT_OR_MESSAGE = "Invalid attachment or message."
    INVALID_ATTACHMENT_STAGING_DIRECTORY = "Invalid attachment staging directory."
    INVALID_CLIENT_VIEW = "Invalid client view."
    INVALID_DOCUMENT_UPLOAD = "Invalid document upload."
    INVALID_EDIT_RECEIPT_IDENTIFIER = "Invalid edit receipt identifier."
    INVALID_HISTORY_CURSOR = "Invalid history cursor."
    INVALID_HISTORY_PREVIEW_SIZE = "Invalid history preview size."
    INVALID_MEMORY_ID = "Invalid memory ID."
    INVALID_MULTIPART_UPLOAD = "Invalid multipart upload."
    INVALID_OR_AMBIGUOUS_TOPIC = "Invalid or ambiguous topic."
    INVALID_REQUEST_PAYLOAD = "Invalid request payload."
    INVALID_SESSION_ID = "Invalid session ID."
    INVALID_SOURCE_MESSAGE_ID = "Invalid source message ID."
    INVALID_SUBMISSION_ID = "Invalid submission ID."
    INVALID_UPDATE_TICKET = "Invalid update ticket."
    LENGTH_MUST_BE_A_POSITIVE_INTEGER = "length must be a positive integer."
    LLM_CALL_FAILED = "LLM call failed: {}"
    LOCAL_CREDENTIALS_REQUIRED = "Local credentials required."
    MAINTENANCE_SUGGESTION_NOT_FOUND = "Maintenance suggestion not found."
    MAX_CHARS_MUST_BE_A_POSITIVE_INTEGER = "max_chars must be a positive integer."
    MEMORY_CHANGED_AFTER_DOCUMENT_REVIEW_REQUEST_FRESH_EVIDENCE = (
        "Memory changed after document review. Request fresh evidence."
    )
    MEMORY_CHANGED_DURING_DOCUMENT_REVIEW_RETRY_THE_IMPORT = (
        "Memory changed during document review. Retry the import."
    )
    MEMORY_HAS_AN_INCOMPLETE_SESSION_SOURCE = "Memory has an incomplete session source."
    MEMORY_NOT_FOUND = "Memory not found."
    MESSAGE_CANNOT_BE_EMPTY = "Message cannot be empty."
    MUST_INCLUDE_A_HOSTNAME = "{} must include a hostname."
    MUST_NOT_CONTAIN_A_USERNAME_OR_PASSWORD = "{} must not contain a username or password."
    MUST_NOT_CONTAIN_BACKSLASHES_WHITESPACE_OR_CONTROL_CHARACTERS = (
        "{} must not contain backslashes, whitespace, or control characters."
    )
    MUST_NOT_TARGET_A_PRIVATE_OR_LOCAL_ADDRESS = "{} must not target a private or local address."
    MUST_NOT_TARGET_THE_LOCAL_HOST = "{} must not target the local host."
    MUST_USE_HTTP_OR_HTTPS = "{} must use http or https."
    NOT_FOUND = "Not found."
    NO_PROVIDER_SUPPORTS_WEB_FETCHING = "No provider supports web fetching."
    NO_SUPPORTED_FILES_FOUND_FOR_IMPORT_ONLY_THE_CURRENT_DIRECTORY = (
        "No supported files found for import; only the current directory level is scanned."
    )
    NO_TEXT_EXTRACTED_SCANNED_DOCUMENTS_OR_IMAGES_NEED_OCR_BEFORE = (
        "No text extracted; scanned documents or images need OCR before importing."
    )
    OFFSET_IS_OUTSIDE_THE_TEXT_RANGE = "offset is outside the text range."
    ONLY_FILE_PATHS_EXPLICITLY_PROVIDED_IN_THIS_USER_MESSAGE_ARE = (
        "Only file paths explicitly provided in this user message are allowed."
    )
    ONLY_THE_LATEST_TURN_CAN_BE_UNDONE = "Only the latest turn can be undone."
    ONLY_THE_LATEST_USER_MESSAGE_CAN_BE_EDITED = "Only the latest user message can be edited."
    OPEN_WEBSEARCH_CANNOT_FETCH_PAGE_CONTENT_OVER_MCP_STDIO_TRANSPORT = (
        "open-websearch cannot fetch page content over MCP (stdio) transport. "
        "Switch to the HTTP transport."
    )
    OPEN_WEBSEARCH_CANNOT_RUN_ON_THIS_DEVICE_INSTALL_NODE_JS_OR_START_THE_DAEMON = (
        "open-websearch cannot run on this device. Install Node.js (npx) or start the daemon."
    )
    PENDING_ITEM_NOT_FOUND = "Pending item not found: {}"
    PENDING_REFERENCES_MUST_IDENTIFY_EXISTING_MEMORIES = (
        "Pending references must identify existing memories."
    )
    PROVIDERS_ENTRIES_MUST_BE_STRINGS = "providers entries must be strings"
    PROVIDERS_MUST_BE_A_LIST_OF_STRINGS = "providers must be a list of strings"
    PROVIDERS_MUST_BE_A_VALID_JSON_ARRAY_OR_PROVIDER_NAME = (
        "providers must be a valid JSON array or provider name"
    )
    PROVIDER_LISTS_MAY_ONLY_CONTAIN_PROVIDER_NAMES = (
        "Provider lists may only contain provider names."
    )
    PROVIDE_A_FILE_COUNT_FOR_STREAMED_DOCUMENTS = "Provide a file count for streamed documents."
    PROVIDE_A_MEMORY_DRAFT_OR_AT_LEAST_ONE_UPDATE = "Provide a memory draft or at least one update."
    PROVIDE_A_NONEMPTY_RECALL_QUERY = "Provide a nonempty recall query."
    PROVIDE_A_START_OR_AN_END_FOR_A_TIME_RANGE = "Provide a start or an end for a time range."
    QUEUED_MESSAGES_MUST_BE_NON_EMPTY_PLAIN_TEXT = "Queued messages must be non-empty plain text."
    QUEUED_MESSAGES_WITH_ATTACHMENTS_CANNOT_BE_INSERTED_MID_TURN = (
        "Queued messages with attachments cannot be inserted mid-turn."
    )
    QUOTA_FOR_COULD_NOT_BE_READ_TRY_AGAIN_LATER = "Quota for {} could not be read. Try again later."
    RECALL_CANDIDATES_CANNOT_BE_EMPTY = "Recall candidates cannot be empty."
    RECALL_LIMIT_MUST_BE_A_POSITIVE_INTEGER = "Recall limit must be a positive integer."
    REOPEN_THE_ORIGINAL_CONVERSATION_TO_RECOVER_THIS_MESSAGE = (
        "Reopen the original conversation to recover this message."
    )
    REQUESTS_MUST_USE_APPLICATION_JSON = "Requests must use application/json."
    REQUEST_BODY_IS_TOO_LARGE = "Request body is too large."
    RESOLVES_TO_A_NON_PUBLIC_ADDRESS_THE_FETCH_WAS_REJECTED = (
        "{} resolves to a non-public address; the fetch was rejected."
    )
    RESPONSE_SIZE_LIMIT_MIB = "Response exceeds the {} MiB limit."
    RESTORE_THE_MATCHING_ATTACHMENT_ARCHIVE = "Restore the matching attachment archive."
    ROUTING_WAS_NOT_SAVED_CHECK_THAT_THE_VAULT_DATABASE_IS_WRITABLE = (
        "Routing was not saved. Check that the Vault database is writable."
    )
    RUN_TURN_WITHOUT_BEGIN_TURN = "run_turn without begin_turn"
    SEARCH_ENGINE_ENTRIES_MUST_BE_STRINGS = "search_engine entries must be strings"
    SEARCH_ENGINE_MUST_BE_A_LIST_OF_STRINGS = "search_engine must be a list of strings"
    SEARCH_ENGINE_MUST_BE_A_STRING_OR_LIST_OF_STRINGS = (
        "search_engine must be a string or list of strings"
    )
    SEARCH_ENGINE_MUST_BE_A_VALID_JSON_ARRAY_OR_ENGINE = (
        "search_engine must be a valid JSON array or engine name"
    )
    SEARCH_IS_DISABLED = "Search is disabled."
    SEARCH_PROVIDER_CANNOT_FETCH_PAGE_CONTENT = "Search provider {} cannot fetch page content."
    SEARCH_PROVIDER_DOES_NOT_USE_AN_API_KEY = "Search provider {} does not use an API key."
    SEARCH_PROVIDER_NEEDS_AN_API_KEY_BEFORE_IT_CAN_BE_ENABLED = (
        "Search provider {} needs an API key before it can be enabled."
    )
    SEARCH_QUERY_CANNOT_BE_EMPTY = "Search query cannot be empty."
    SEARXNG_INSTANCE_URL_CANNOT_BE_EMPTY = "SearXNG instance URL cannot be empty."
    SEARXNG_INSTANCE_URL_HAS_AN_INVALID_PORT = "SearXNG instance URL has an invalid port."
    SEARXNG_INSTANCE_URL_MUST_INCLUDE_A_HOSTNAME = "SearXNG instance URL must include a hostname."
    SEARXNG_INSTANCE_URL_MUST_NOT_CONTAIN_A_USERNAME_OR_PASSWORD = (
        "SearXNG instance URL must not contain a username or password."
    )
    SEARXNG_INSTANCE_URL_MUST_NOT_CONTAIN_QUERY_PARAMETERS_OR_FRAGMENTS = (
        "SearXNG instance URL must not contain query parameters or fragments."
    )
    SEARXNG_INSTANCE_URL_MUST_USE_HTTP_OR_HTTPS = "SearXNG instance URL must use http or https."
    SEARXNG_IS_NOT_CONFIGURED_SET_SEARXNG_BASE_URL_IN_SEARCH_TOML = (
        "SearXNG is not configured. Start an instance at the default address or set "
        "search.searxng_base_url in search.toml."
    )
    SELECT_ONLY_ONE_SESSION_ACTION = "Select only one session action."
    SEND_A_JSON_CONFIRMATION = "Send a JSON confirmation."
    SEND_FILES_AS_MULTIPART_FORM_DATA = "Send files as multipart form data."
    SHORTCUT_ACTION_IS_NOT_CUSTOMIZABLE = "Shortcut action is not customizable: {}."
    SHORTCUT_COMBO_IS_INVALID = (
        "Invalid shortcut {}. Use Ctrl or Alt with a letter, digit, or F1-F12."
    )
    SHORTCUT_CONFLICTS_WITH_ACTION = "Shortcut {} is already used by {}."
    SHORTCUT_IS_RESERVED_BY_THE_BROWSER = "Shortcut {} is reserved by the browser."
    SESSION_COULD_NOT_BE_DELETED_THE_FILE_WAS_KEPT = (
        "Session could not be deleted; the file was kept."
    )
    SESSION_COULD_NOT_BE_RESTORED = "Session could not be restored."
    SESSION_HISTORY_COULD_NOT_BE_READ = "Session history could not be read."
    SESSION_NOT_FOUND = "Session not found."
    SETTINGS_COULD_NOT_BE_SAVED_CHECK_THAT_THE_VAULT_DATABASE_IS_WRITABLE = (
        "Settings could not be saved. Check that the Vault database is writable."
    )
    SOFTWARE_UPDATE_SERVICE_UNAVAILABLE = "Software update service unavailable."
    SOURCE_DOES_NOT_IDENTIFY_A_UNIQUE_USER_MESSAGE = (
        "Source does not identify a unique user message."
    )
    SOUL_TEXT_CONTAINS_NULL_BYTES = "Soul text cannot contain NUL bytes."
    STOPPED_BY_USER = "Stopped by user"
    STRICT_STRATEGY_REQUIRES_AT_LEAST_ONE_PROVIDER = (
        "strict strategy requires at least one provider"
    )
    SUBMIT_SLASH_COMMANDS_THROUGH_THE_COMMAND_INTERFACE = (
        "Submit slash commands through the command interface."
    )
    SUPPLY_ONLY_ONE_EDITED_TEXT_FIELD = "Supply only one edited text field."
    TEMPORARY_DOWNLOAD_STORAGE_IS_UNAVAILABLE = "Temporary download storage is unavailable."
    THE_API_KEY_MUST_BE_1_TO_CHARACTERS_AND_CONTAIN_NO_CONTROL_CHARACTERS = (
        "The API key must be 1 to {} characters and contain no control characters."
    )
    THE_SYSTEM_CREDENTIAL_STORE_IS_UNAVAILABLE_THE_API_KEY_WAS_NOT_DELETED = (
        "The system credential store is unavailable. The API key was not deleted."
    )
    THE_SYSTEM_CREDENTIAL_STORE_IS_UNAVAILABLE_THE_API_KEY_WAS_NOT_SAVED = (
        "The system credential store is unavailable. The API key was not saved."
    )
    THE_CORRECTION_IS_EMPTY_OR_CONTAINS_CREDENTIALS = (
        "The correction is empty or contains credentials."
    )
    THE_DATA_RESULTS_FIELD_HAS_AN_INVALID_TYPE = "The data.results field has an invalid type."
    THE_EXTRACT_RESPONSE_HAS_AN_INVALID_STRUCTURE = "The extract response has an invalid structure."
    THE_FACT_DATE_DOES_NOT_EXIST = "The fact date does not exist."
    THE_FACT_END_DATE_CANNOT_BE_EARLIER_THAN_ITS_START = (
        "The fact end date cannot be earlier than its start date."
    )
    THE_FILE_EXCEEDS_20_MIB_SPLIT_IT_BEFORE_IMPORTING = (
        "The file exceeds 20 MiB. Split it before importing."
    )
    THE_IMPORT_CONTENT_IS_EMPTY = "The import content is empty."
    THE_LATEST_TURN_CHANGED_REFRESH_BEFORE_UNDOING = (
        "The latest turn changed; refresh before undoing."
    )
    THE_MEMORY_CHANGED_REFRESH_BEFORE_CORRECTING_IT = (
        "The memory changed. Refresh before correcting it."
    )
    THE_MEMORY_CHANGED_REFRESH_BEFORE_DEPRECATING_IT = (
        "The memory changed. Refresh before deprecating it."
    )
    CHECK_THE_MEMORY_CONTEXT = "Check the memory context."
    CONFIRM_BEFORE_DEPRECATING_A_MEMORY = "Confirm before deprecating a memory."
    THE_MEMORY_ID_ALREADY_IDENTIFIES_A_DIFFERENT_FACT = (
        "The memory ID already identifies a different fact."
    )
    THE_MESSAGE_WAS_NOT_INSERTED = "The message was not inserted."
    THE_MODEL_RETURNED_NO_VISIBLE_ANSWER_RETRY_OR_SELECT_ANOTHER = (
        "The model returned no visible answer. Retry or select another model."
    )
    THE_ORIGINAL_SOURCE_MESSAGE_IS_UNAVAILABLE = "The original source message is unavailable."
    THE_ORIGINAL_TURN_WAS_KEPT_RETRY_THIS_EDIT = "The original turn was kept. Retry this edit."
    THE_PROFILE_SUMMARY_CANNOT_BE_EMPTY = "The profile summary cannot be empty."
    THE_QUERY_EMBEDDING_IS_INVALID = "The query embedding is invalid."
    THE_RELATED_PENDING_ITEMS_COULD_NOT_BE_READ = "The related pending items could not be read."
    THE_RESPONSE_BODY_IS_NOT_A_JSON_OBJECT = "The response body is not a JSON object."
    THE_RESPONSE_DID_NOT_INCLUDE_CONTENT = "The response did not include content."
    THE_RESPONSE_IS_MISSING_THE_DATA_OBJECT = "The response is missing the data object."
    THE_RESPONSE_IS_NOT_VALID_JSON_ENABLE_JSON_UNDER_SEARCH = "The response is not valid JSON; enable json under search.formats in the SearXNG settings.yml."
    THE_RESULTS_FIELD_HAS_AN_INVALID_TYPE = "The results field has an invalid type."
    THE_SERVICE_IS_RESTARTING_FOR_AN_UPDATE = "The service is restarting for an update."
    THE_SERVICE_IS_SHUTTING_DOWN = "The service is shutting down."
    THE_SESSION_CHANGED_WHILE_IT_WAS_BEING_LOADED = "The session changed while it was being loaded."
    THE_SESSION_HAS_NOT_STARTED = "The session has not started."
    THE_SOURCE_USER_MESSAGE_IS_UNAVAILABLE_NO_MEMORY_WAS_WRITTEN = (
        "The source user message is unavailable. No memory was written."
    )
    THE_TARGET_MEMORY_DOES_NOT_EXIST = "The target memory does not exist."
    THE_TARGET_MUST_BE_AN_ACTIVE_MEMORY = "The target must be an active memory."
    THIS_CANDIDATE_IS_NO_LONGER_PENDING = "This candidate is no longer pending."
    THIS_DELIVERY_ID_BELONGS_TO_ANOTHER_MESSAGE = "This delivery ID belongs to another message."
    THIS_HOST_IS_NOT_ALLOWED = "This Host is not allowed."
    THIS_INFERENCE_IS_DEPRECATED = "This inference is deprecated."
    THIS_MESSAGE_ALREADY_HAS_A_DIFFERENT_REPLACEMENT = (
        "This message already has a different replacement."
    )
    THIS_MESSAGE_IS_NO_LONGER_AVAILABLE = "This message is no longer available."
    THIS_MESSAGE_IS_NO_LONGER_QUEUED = "This message is no longer queued."
    THIS_MESSAGE_IS_NO_LONGER_THE_LATEST_REFRESH_THE_CONVERSATION = (
        "This message is no longer the latest. Refresh the conversation."
    )
    THIS_PENDING_ITEM_WAS_ALREADY_APPROVED_WITH_DIFFERENT_TEXT = (
        "This pending item was already approved with different text."
    )
    THIS_REPLY_HAS_ALREADY_FINISHED = "This reply has already finished."
    THIS_SESSION_STILL_HAS_QUEUED_MESSAGES = "This session still has queued messages."
    THIS_TOOL_RESULT_IS_NO_LONGER_AVAILABLE = "This tool result is no longer available."
    THIS_TURN_IS_UNAVAILABLE_RELOAD_SESSION_HISTORY = (
        "This turn is unavailable. Reload session history."
    )
    THIS_TURN_S_UNDO_RECORDS_ARE_MISSING_RESTORE_A_COMPLETE = (
        "This turn's undo records are missing. Restore a complete backup to undo it."
    )
    UNDO_ALREADY_IN_PROGRESS = "Undo already in progress."
    UNKNOWN_BACKEND_OPERATION = "Unknown backend operation."
    UNKNOWN_ERROR = "Unknown error."
    UNKNOWN_EXTERNAL_FETCH_PROVIDER = "Unknown external fetch provider: {}"
    UNKNOWN_EXTERNAL_SEARCH_PROVIDER = "Unknown external search provider: {}"
    UNKNOWN_OPERATION = "Unknown operation."
    UNKNOWN_OPTIONAL_SEARCH_PROVIDER = "Unknown optional search provider: {}"
    UNKNOWN_SEARCH_PROVIDER = "Unknown search provider: {}."
    UNKNOWN_PROVIDER = "Unknown provider."
    UNKNOWN_PROVIDER_ACTION = "Unknown provider action."
    UNKNOWN_SOURCE_MEMORY_IN_THE_SELECTED_REVISION = (
        "Unknown source memory in the selected revision."
    )
    UNSUPPORTED_FILE_FORMAT_EXPORT_IT_AS_TXT_MARKDOWN_OR_A = (
        "Unsupported file format: {}. Export it as TXT, Markdown, or a common document format."
    )
    UNSUPPORTED_SEARCH_ENGINE = "unsupported search engine {}"
    UNSUPPORTED_SEARCH_STRATEGY = "unsupported search strategy: {}"
    USE_A_TOPIC_NAME_OR_A_RELATIVE_TOPIC_SUCH_AS = (
        "Use a topic name or a relative topic such as general/reading."
    )
    CONFIGURE_WEB_SHARE_BEFORE_ROUTE = (
        "Configure ngrok sharing locally via `syvrio web share --domain <domain> --github-id <id>` "
        "before enabling route acceleration."
    )
    UNSUPPORTED_NGROK_ROUTE_KEY = (
        "Unsupported ngrok route key; choose an available region or leave empty for auto."
    )
    USE_DOMAIN_TO_PROVIDE_THE_FULL_NGROK_HOSTNAME_FOR_EXAMPLE = (
        "Use --domain to provide the full ngrok hostname, for example demo.ngrok-free.dev."
    )
    USE_GITHUB_ID_TO_PROVIDE_THE_NUMERIC_GITHUB_ACCOUNT_ALLOWED = (
        "Use --github-id to provide the numeric GitHub account allowed to sign in."
    )
    USE_RUN_OR_STATUS = "Use run or status."
    INVALID_SESSION_DATE_FORMAT = "Date must use YYYY, YYYY-MM, or YYYY-MM-DD format."
    INVALID_SESSION_DATE_RANGE = "start_date must not be later than end_date."
    INVALID_SESSION_LIST_LIMIT = "limit must be between 1 and 50."
    INVALID_SESSION_LIST_OFFSET = "offset must be 0 or greater."
    INVALID_SESSION_QUERY_LENGTH = "query must be at most 160 characters."
    INVALID_SESSION_READ_CURSOR_COMBINATION = (
        "Provide at most one of anchor_message_id, before_seq, or after_seq."
    )
    INVALID_SESSION_READ_LIMIT = "max_messages must be between 1 and 20."
    INVALID_SESSION_READ_CHARS = "max_chars must be between 200 and 8000."
    INVALID_SESSION_READ_ORDER = "order must be latest or oldest."
    VAULT_DATABASE_IS_CURRENTLY_BUSY = "The Vault database is busy. Try again later."
    WAIT_FOR_ACTIVE_WORK_TO_FINISH_BEFORE_UPDATING = (
        "Wait for active work to finish before updating."
    )


class SyvrioError(Exception):
    """Syvrio 在用户可达路径主动报告的失败所共用的基类。"""


class UnknownOperationError(SyvrioError):
    """请求的后端操作名不存在；与操作内部的领域性 KeyError（未命中）区分。"""


class ErrorCode:
    """前后端共享的错误码常量。"""

    INVALID_REQUEST = "invalid_request"
    INVALID_VIEW = "invalid_view"
    INVALID_OPERATION = "invalid_operation"
    INVALID_IMPORT = "invalid_import"
    INVALID_UPDATE = "invalid_update"
    INVALID_TOPIC = "invalid_topic"
    INVALID_MEMORY = "invalid_memory"
    INVALID_DECISION = "invalid_decision"
    INVALID_QUERY = "invalid_query"
    INVALID_ACTION = "invalid_action"
    INVALID_SESSION_ID = "invalid_session_id"
    INVALID_UPLOAD = "invalid_upload"
    INVALID_TITLE = "invalid_title"
    EMPTY_MESSAGE = "empty_message"
    COMMAND_REQUIRED = "command_required"

    NOT_FOUND = "not_found"
    SESSION_NOT_FOUND = "session_not_found"
    ATTACHMENT_NOT_FOUND = "attachment_not_found"
    ATTACHMENT_UNAVAILABLE = "attachment_unavailable"
    TURN_NOT_FOUND = "turn_not_found"
    MEMORY_UNAVAILABLE = "memory_unavailable"
    UNKNOWN_PROVIDER = "unknown_provider"

    FORBIDDEN = "forbidden"
    UNTRUSTED_HOST = "untrusted_host"
    UNTRUSTED_ORIGIN = "untrusted_origin"

    CONFIRMATION_REQUIRED = "confirmation_required"
    CONFIRM_REQUIRED = "confirm_required"
    MEMORY_CHANGED = "memory_changed"
    MAINTENANCE_CHANGED = "maintenance_changed"
    SESSION_PROTECTED = "session_protected"
    PENDING_CHANGED = "pending_changed"
    STALE_MESSAGE = "stale_message"
    SESSION_MISMATCH = "session_mismatch"
    ARCHIVE_REQUIRED = "archive_required"
    SUBMISSION_CONFLICT = "submission_conflict"
    DELIVERY_UNKNOWN = "delivery_unknown"
    UPDATE_BUSY = "update_busy"
    UPDATE_UNMANAGED = "update_unmanaged"

    UPDATE_ERROR = "update_error"
    UPDATE_UNAVAILABLE = "update_unavailable"
    TURN_UNAVAILABLE = "turn_unavailable"
    EDIT_NOT_SENT = "edit_not_sent"
    CLIENT_BUSY = "client_busy"
    SHUTTING_DOWN = "shutting_down"

    SESSION_UNREADABLE = "session_unreadable"
    DELETE_FAILED = "delete_failed"
    INTERNAL_ERROR = "internal_error"
    CONFIG_UNWRITABLE = "config_unwritable"

    DOWNLOAD_STORAGE_FULL = "download_storage_full"
    DOWNLOAD_STORAGE_ERROR = "download_storage_error"
    ARCHIVE_FAILED = "archive_failed"
    UPLOAD_TOO_LARGE = "upload_too_large"
    HTTP_ERROR = "http_error"

    BUSY = "busy"
    EDIT_CONFLICT = "edit_conflict"
    INACTIVE_TURN = "inactive_turn"
    INSERTION_UNAVAILABLE = "insertion_unavailable"

    # 联网搜索设置被拒绝的原因：供应商、Key 与路由。
    SEARCH_UNKNOWN_PROVIDER = "search_unknown_provider"
    SEARCH_KEY_NOT_SUPPORTED = "search_key_not_supported"
    SEARCH_KEY_REQUIRED = "search_key_required"
    SEARCH_INVALID_ROUTING = "search_invalid_routing"
    SEARCH_INVALID_KEY = "search_invalid_key"
    SEARCH_CONFIG_UNWRITABLE = "search_config_unwritable"
    SEARCH_CREDENTIAL_STORE = "search_credential_store"
    SEARCH_QUOTA_UNAVAILABLE = "search_quota_unavailable"
