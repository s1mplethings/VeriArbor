"""One pure final text request serializer for Gateway and local preflight."""
import json
from .streaming_sse import configure_streamed_chat_request

ADAPTER_MAX_OUTPUT_TOKENS = 131072  # Existing Lab text ingress ceiling, not a vendor limit.

def unsupported_qwen_keywords(schema):
    unsupported={'uniqueItems','contains','minContains','maxContains','additionalItems','multipleOf','patternProperties','propertyNames'}
    found=set()
    def visit(node):
        if not isinstance(node,dict):return
        found.update(unsupported.intersection(node))
        for key in ('properties','$defs','definitions','dependentSchemas','patternProperties'):
            children=node.get(key)
            if isinstance(children,dict):
                for child in children.values():visit(child)
        for key in ('items','additionalProperties','if','then','else','not','contains','propertyNames'):visit(node.get(key))
        for key in ('allOf','anyOf','oneOf','prefixItems'):
            children=node.get(key)
            if isinstance(children,list):
                for child in children:visit(child)
    visit(schema);return sorted(found)

def reasoning_parameters(provider_id,model,effort):
    """Actual admitted chat adapter modes, not all vendor API capabilities.

    Source: Alibaba Model Studio /deep-thinking (Qwen3.8 hybrid thinking).
    `enabled` means on; it is not a claim about a vendor 'high' intensity.
    """
    if provider_id=='qwen' and (model=='qwen3.8-flash' or model.startswith('qwen3.8-max')):
        if effort not in {'none','enabled'}:raise ValueError('unsupported_reasoning_contract: Qwen3.8 supports none/enabled in this adapter')
        return {'enable_thinking':effort=='enabled'}
    if effort!='none':raise ValueError('unsupported_reasoning_contract: mode has no verified adapter mapping')
    return {'reasoning_effort':'none'}


def text_payload(provider_id,model,system,user,response_format,temperature,max_tokens,reasoning_effort='none'):
    if type(max_tokens) is not int or not 0<max_tokens<=ADAPTER_MAX_OUTPUT_TOKENS:
        raise ValueError('ADAPTER_OUTPUT_LIMIT_UNSUPPORTED: explicit allocation must be within '+str(ADAPTER_MAX_OUTPUT_TOKENS))
    mode=reasoning_parameters(provider_id,model,reasoning_effort)
    response_format=dict(response_format);schema=(response_format.get('json_schema') or {}).get('schema')
    unsupported=unsupported_qwen_keywords(schema) if provider_id=='qwen' else []
    adapted=response_format.get('type')=='json_schema' and (provider_id=='deepseek' or bool(unsupported))
    if adapted:
        system+='\nReturn one JSON object matching this JSON Schema exactly: '+json.dumps(schema,ensure_ascii=False)
        response_format={'type':'json_object'}
    if reasoning_effort!='none' and schema:
        # Avoid claiming native structured-output support in thinking mode.
        # The unchanged full local schema remains mandatory after completion.
        if not adapted:system+='\nReturn one JSON object matching this JSON Schema exactly: '+json.dumps(schema,ensure_ascii=False)
        response_format={};adapted=True
    payload=dict(model=model,messages=[dict(role='system',content=system),dict(role='user',content=user)],temperature=temperature,max_tokens=max_tokens,**mode)
    if provider_id=='qwen' and model.startswith('qwen3.8-max'):payload['max_completion_tokens']=payload.pop('max_tokens')
    if provider_id=='qwen' and model=='qwen3.8-flash':
        payload['max_completion_tokens']=payload.pop('max_tokens')
    if response_format:payload['response_format']=response_format
    return payload,unsupported,adapted

def serialize_text_payload(payload):
    return json.dumps(configure_streamed_chat_request(payload),ensure_ascii=False,separators=(',',':')).encode('utf-8')

MAX_INPUT_TOKEN_CEILING = 1_000_000  # Existing Gateway per-request protocol ceiling; not cumulative budget.

# Conservative reservation safety factor. The compatible BPE tokenizer
# (cl100k_base) under-counts the target models' JSON-encoded requests by
# ~13.5% in local calibration (3.83 vs 3.37 bytes/token). 30% covers that
# mismatch plus protocol/template overhead without re-introducing the old
# byte-based over-reservation.
TOKEN_RESERVATION_SAFETY_FACTOR = 1.3
TOKEN_FRAMING_ALLOWANCE = 256  # tokens for the request envelope outside `body`.


def _estimate_input_tokens(body: bytes):
    """Token estimate via a compatible BPE tokenizer; None when unavailable.

    Counts the full serialized request body, not just the user message. When no
    tokenizer is available, the caller falls back to bytes, which is a strict
    upper bound for tokens (each token is at least one byte).
    """
    try:
        import tiktoken
        encoding = tiktoken.get_encoding('cl100k_base')
        return len(encoding.encode(body.decode('utf-8', errors='replace')))
    except Exception:
        return None


def input_size(body,ceiling):
    payload_bytes=len(body)
    estimated=_estimate_input_tokens(body)
    if estimated is None:
        # No tokenizer: bytes is a strict, conservative token upper bound.
        estimated=payload_bytes
    reserved=int(estimated*TOKEN_RESERVATION_SAFETY_FACTOR)+TOKEN_FRAMING_ALLOWANCE
    valid=type(ceiling) is int and 0<ceiling<=MAX_INPUT_TOKEN_CEILING and reserved<=ceiling
    return {'request_bytes':payload_bytes,'estimated_input_tokens':estimated,
            'framing_allowance_tokens':TOKEN_FRAMING_ALLOWANCE,'conservative_input_upper':reserved,
            'input_token_ceiling':ceiling,'within_ceiling':valid,'excess':max(0,reserved-ceiling) if type(ceiling) is int else None,
            'basis':'BPE tokenizer estimate + %.0f%% safety margin + framing allowance; not supplier usage'%((TOKEN_RESERVATION_SAFETY_FACTOR-1)*100)}

def completion_preflight(*,system,user,schema_name,schema,config,ceiling):
    return input_size(completion_wire(system=system,user=user,schema_name=schema_name,schema=schema,config=config),ceiling)


def completion_wire(*,system,user,schema_name,schema,config):
    if not config.model_id:raise ValueError('exact model identity required for final wire preflight')
    fmt={'type':'json_schema','json_schema':{'name':schema_name,'strict':True,'schema':dict(schema)}} if schema is not None else {}
    if schema is None and schema_name=='cgkn_semantic_v1':fmt={'type':'json_schema','json_schema':{'name':schema_name,'strict':False,'schema':{'type':'object'}}}
    # Lab text ingress: ComparisonOptions strips system; chat/responses add the
    # role prefix before service strips the conversation. Test against Lab ingress.
    system=system.strip()
    user=('user: '+user).strip()
    payload,_,_=text_payload(config.model,config.model_id,system,user,fmt,float(config.temperature),config.max_output_tokens,config.reasoning_effort)
    body=serialize_text_payload(payload)
    return body
