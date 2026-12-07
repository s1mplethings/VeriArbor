"""Public completion dispositions; never imply business acceptance or retry safety."""
REASONS = frozenset({'MODEL_STOP','OUTPUT_TOKEN_LIMIT','TOOL_FINISHED','TOOL_INTERRUPTED',
                    'STREAM_TRUNCATED','TRANSPORT_INTERRUPTED','SCHEMA_INCOMPLETE','TIMEOUT','PROVIDER_ERROR','UNKNOWN'})

def classify_finish(reason):
    if reason in REASONS:
        return reason
    return {'stop':'MODEL_STOP','completed':'MODEL_STOP','length':'OUTPUT_TOKEN_LIMIT','max_tokens':'OUTPUT_TOKEN_LIMIT','max_output_tokens':'OUTPUT_TOKEN_LIMIT',
            'tool_calls':'TOOL_FINISHED','function_call':'TOOL_FINISHED',
            'stream_eof_without_done':'STREAM_TRUNCATED','stream_tool_interrupted':'TOOL_INTERRUPTED',
            'stream_output_token_limit':'OUTPUT_TOKEN_LIMIT','stream_tool_finished':'TOOL_FINISHED',
            'timeout':'TIMEOUT','schema_incomplete':'SCHEMA_INCOMPLETE',
            'transport_interrupted':'TRANSPORT_INTERRUPTED','provider_error':'PROVIDER_ERROR'}.get(reason,'UNKNOWN')


# Only explicit transport/network evidence maps to TRANSPORT. An unresolved or
# non-network cause must not be defaulted to a network claim: schema rejections
# and route/identity mismatches have their own responsibility layers, and a
# genuinely unknown reason stays UNKNOWN.
_TRANSPORT_REASONS = frozenset({
    'network_unavailable_before_send', 'provider_queue_deadline', 'gateway_busy',
    'provider_rate_limited', 'unexpected_transport_failure', 'provider_outcome_unknown',
    'stream_client_disconnected', 'stream_invalid_transport_chunk',
    'stream_unterminated_event', 'gateway_stream_unsupported_transfer_encoding',
    'gateway_stream_eof_without_complete', 'GATEWAY_SETUP_TIMEOUT',
})

_SCHEMA_REASONS = frozenset({'schema_validation_failed', 'schema_incomplete'})

_IDENTITY_REASONS = frozenset({
    'model_identity_mismatch', 'gateway_stream_identity_mismatch',
    'gateway_stream_sequence_mismatch', 'gateway_stream_session_mismatch',
    'gateway_duplicate_submission', 'gateway_stream_duplicate_start',
    'gateway_stream_missing_start',
})


def failure_origin(reason):
    """Classify the observed failure type; never guess a responsibility layer.

    A provider length terminal is not a local token measurement. Byte/event
    guards are adapter limits; neither family implies a broken network. Schema
    rejections keep their validation-failure nature (MODEL_OUTPUT) without
    asserting that the model — rather than a conflicting Host contract — is at
    fault; root-cause attribution stays with the consumers that hold the
    actual schema and tool surface. Only explicit transport evidence maps to
    TRANSPORT, and an unresolved reason stays UNKNOWN.
    """
    if reason in {'stream_output_token_limit', 'length', 'max_tokens', 'max_output_tokens'}:
        return {'failure_class':'output_limit', 'failure_domain':'MODEL_OUTPUT',
                'limit_origin':'provider_finish_reason'}
    if reason in {'stream_text_too_large','stream_reasoning_too_large','stream_wire_too_large',
                  'stream_line_too_large','stream_event_too_large','stream_too_many_events'}:
        return {'failure_class':'output_limit', 'failure_domain':'HARNESS',
                'limit_origin':'local_stream_guard'}
    if reason in _SCHEMA_REASONS:
        return {'failure_class':'schema', 'failure_domain':'MODEL_OUTPUT'}
    if reason in _IDENTITY_REASONS:
        return {'failure_class':'identity', 'failure_domain':'HARNESS'}
    if reason in _TRANSPORT_REASONS:
        return {'failure_class':'network', 'failure_domain':'TRANSPORT'}
    return {'failure_class':'unknown', 'failure_domain':'UNKNOWN'}


def finish_disposition(reason, *, outcome_unknown=False, partial_verified=False, retry_safe=False):
    """Public recovery advice, not permission to replay an operation."""
    classified = classify_finish(reason)
    if outcome_unknown:
        action = 'reconcile'
    elif classified == 'OUTPUT_TOKEN_LIMIT':
        action = 'continue' if partial_verified else 'split'
    elif classified in {'MODEL_STOP','TOOL_FINISHED'}:
        action = 'inspect'
    elif classified in {'TIMEOUT','TRANSPORT_INTERRUPTED','PROVIDER_ERROR'} and retry_safe:
        action = 'retry'
    elif classified == 'UNKNOWN':
        action = 'escalate'
    else:
        action = 'inspect'
    return {'finish_reason':classified, 'raw_finish_reason':reason, 'disposition':action,
            'acceptance':'NOT_INFERRED'}
