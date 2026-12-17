"""Loopback Project preference surface; a deterministic adapter, never a planner.

One Host process may serve multiple separately authorized projects. No external
frontend/backend, database, model call, or execution loop is created here.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, unquote
import hmac
import json

from cgkn.state.project_evidence import projection, submit, reevaluate

PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Project preferences</title>
<style>body{font:16px system-ui;color:#18312d;background:#f4f6f2;margin:0}main{max-width:920px;margin:auto;padding:32px}
h1{font-size:30px}h2{font-size:21px}section,article{background:white;border:1px solid #d5ded5;border-radius:10px;padding:20px;margin:16px 0}
label{display:block;font-weight:600;margin-bottom:10px}button,input,select,textarea{font:inherit;padding:9px;margin:5px;border:1px solid #a8b8ad;border-radius:5px}
button{cursor:pointer;background:#e5efe8}button[aria-pressed="true"]{background:#c2dfcc;border-color:#376e4d}small,.muted{color:#566860}pre{white-space:pre-wrap;overflow-wrap:anywhere}select{max-width:100%}
.status{padding:8px 12px;background:#e4eee6;border-radius:5px}#error{color:#9b2525}textarea{box-sizing:border-box;width:95%}</style></head>
<body><main><p class="muted">Veri · Human guidance</p><h1 id="title">Project preferences</h1>
<p id="goal"></p><p id="status" class="status">Connecting…</p><p id="error" role="alert"></p>
<label>Context <select id="context"><option value="">Global</option></select></label>
<label>Object <select id="object"><option value="">All objects</option></select></label>
<button id="reevaluate">Re-evaluate project now</button><div id="fields"></div>
<section><h2>Questions from project roles</h2><div id="role-questions"></div></section>
<section><h2>Add guidance at any time</h2><p>Your original text is preserved. An uncertain interpretation requires your confirmation.</p>
<textarea id="guidance" maxlength="2000" aria-label="Additional guidance"></textarea><button id="save-guidance">Save guidance</button></section>
<section><h2>Interpretations to confirm</h2><div id="interpretations"></div></section>
<section><h2>Confirmed and inferred preferences</h2><div id="preferences"></div></section>
<section><h2>Conflicts and machine reliability</h2><div id="reliability"></div></section>
<section><h2>Recent preference history</h2><div id="history"></div></section></main>
<script>
const base=location.pathname, key='veri-preferences:'+base;
if(location.hash){sessionStorage.setItem(key,location.hash.slice(1));history.replaceState(null,'',base);}
let current=null,dirty=false;
const el=id=>document.getElementById(id), node=(tag,text)=>{let n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
async function api(suffix='',payload){let response=await fetch(base+suffix,{method:payload?'POST':'GET',headers:{'Authorization':'Bearer '+(sessionStorage.getItem(key)||''),'Content-Type':'application/json'},body:payload?JSON.stringify(payload):undefined,cache:'no-store'});let data=await response.json();if(!response.ok)throw Error(data.error||'Request rejected');return data;}
async function save(field,answer,extra={}){
    const pendingKey=key+':pending:'+field;
    const submitted={field_id:field,answer,surface_revision:current.revision,...extra};
    const saved=sessionStorage.getItem(pendingKey);
    const pending=saved?JSON.parse(saved):null;
    const same=pending&&JSON.stringify({...pending,request_id:undefined,surface_revision:undefined})
        ===JSON.stringify({...submitted,surface_revision:undefined});
    const payload=same?pending:{request_id:crypto.randomUUID(),...submitted};
    sessionStorage.setItem(pendingKey,JSON.stringify(payload));
    try{
        await api('/evidence',payload);
        sessionStorage.removeItem(pendingKey);dirty=false;await refresh(true);
    }catch(e){
        if(['PREFERENCE_SURFACE_STALE','ROLE_QUESTION_VERSION_CHANGED','ROLE_QUESTION_ANSWER_CHANGED'].includes(e.message)){
            sessionStorage.removeItem(pendingKey);dirty=false;await refresh(true);
        }
        el('error').textContent=e.message;
    }
}
function renderRoleQuestions(questions){
    const container=el('role-questions');
    container.replaceChildren();
    for(const question of questions){
        const box=node('article');
        const response=question.response;
        const extra={question_ref:question.ref};
        if(response)extra.supersedes=response.ref;
        box.append(node('h3',question.prompt),node('p',question.decision_impact),
            node('small','From '+question.author+' · Recommendation '+question.recommendation));
        if(response)box.append(node('p',response.status==='RETRACTED'?'Answer withdrawn':'Your answer: '+response.answer));
        for(const option of question.options){
            const button=node('button',option.label);
            button.onclick=()=>save(question.field_id,option.label,extra);
            box.append(node('p',option.consequence),button);
        }
        const other=node('input'), reply=node('button','Send own answer'), unsure=node('button','Not sure');
        other.maxLength=2000;other.setAttribute('aria-label','Answer for '+question.prompt);
        other.oninput=()=>dirty=true;
        reply.onclick=()=>save(question.field_id,other.value,extra);
        unsure.onclick=()=>save(question.field_id,'NOT_SURE',extra);
        box.append(other,reply,unsure);
        if(response&&response.status==='ACTIVE'){
            const withdraw=node('button','Withdraw answer');
            withdraw.onclick=()=>save(question.field_id,response.answer,{...extra,retract:true});
            box.append(withdraw);
        }
        container.append(box);
    }
}
function render(data){current=data;el('error').textContent='';el('title').textContent=data.surface.title;el('goal').textContent=data.goal;el('status').textContent=data.status;renderRoleQuestions(data.role_questions);
let selected=el('context').value;let contexts=[...new Set(Object.values(data.specs).map(s=>s.context_scope.context_identity).filter(Boolean))];el('context').replaceChildren(new Option('All contexts',''),...contexts.map(c=>new Option('Context '+c.slice(0,8),c)));el('context').value=selected;
let selectedObject=el('object').value;let objects=[...new Set(data.surface.fields.filter(f=>f.scope.context_identity===selected).map(f=>f.scope.object_id).filter(Boolean))];el('object').replaceChildren(new Option('All objects',''),...objects.map(o=>new Option(o,o)));el('object').value=objects.includes(selectedObject)?selectedObject:'';
el('fields').replaceChildren();for(const field of data.surface.fields){if(field.scope.kind!=='GLOBAL'&&field.scope.context_identity!==selected)continue;if(field.scope.kind==='OBJECT_SCOPED'&&field.scope.object_id!==el('object').value)continue;
let box=node('article'),label=node('label',field.label),description=node('p',field.description);box.append(label,description,node('small',field.scope.kind==='GLOBAL'?'Applies to all contexts':field.scope.kind==='OBJECT_SCOPED'?'Applies to this object':'Applies to this context'));
let question=data.questions.find(q=>q.field_id===field.id);if(question)box.append(node('p',question.reason+' — '+question.decision_impact));
let previous=data.preferences.find(p=>p.value.field_id===field.id);let extra=previous&&JSON.stringify(previous.value.scope)===JSON.stringify(field.scope)?{supersedes:previous.reference}:{};
if(field.type==='pairwise'){box.append(node('p','Examples / candidates'));['A','B'].forEach((v,i)=>{let b=node('button',v+': '+field.options[i]);b.setAttribute('aria-pressed',String(previous?.value.answer===v));b.onclick=()=>save(field.id,v,extra);box.append(b);});['BOTH','NEITHER'].forEach(v=>{let b=node('button',v==='BOTH'?'Both':'Neither');b.onclick=()=>save(field.id,v,extra);box.append(b);});}
else {let input;if(['choice','multi-choice'].includes(field.type)){input=node('select');input.multiple=field.type==='multi-choice';for(let option of field.options)input.append(new Option(option,option));}
else {input=node('input');input.type=field.type==='toggle'?'checkbox':field.type==='scale'?'number':'text';input.maxLength=2000;if(field.type==='scale'){input.min=0;input.max=10;}}
if(previous){if(field.type==='toggle')input.checked=previous.value.answer===true;else if(field.type==='multi-choice')for(let option of input.options)option.selected=Array.isArray(previous.value.answer)&&previous.value.answer.includes(option.value);else if(!['NO_PREFERENCE','NOT_SURE'].includes(previous.value.answer))input.value=previous.value.answer;}
input.setAttribute('aria-label',field.label);input.oninput=()=>dirty=true;box.append(input);let b=node('button','Save');b.onclick=()=>save(field.id,field.type==='toggle'?input.checked:field.type==='scale'?Number(input.value):field.type==='multi-choice'?[...input.selectedOptions].map(o=>o.value):input.value,extra);box.append(b);}
for(let answer of ['NO_PREFERENCE','NOT_SURE']){let b=node('button',answer==='NO_PREFERENCE'?'No preference':'Not sure');b.onclick=()=>save(field.id,answer,extra);box.append(b);}el('fields').append(box);}
el('preferences').replaceChildren(...data.preferences.map(p=>node('p',p.value.claim+': '+JSON.stringify(p.value.answer)+' · '+(p.value.source_kind==='HUMAN_HISTORICAL'?'Inferred from history':'Your choice')+' · '+p.value.confidence.toLowerCase()+' confidence')));
el('history').replaceChildren(...data.history.slice(-20).reverse().map(p=>node('p',new Date(p.timestamp).toLocaleString()+' · '+p.value.claim+' = '+JSON.stringify(p.value.answer)+' · '+(p.superseded?'Superseded':'Current record'))));
el('reliability').replaceChildren(node('p',data.conflicts.length?data.conflicts.length+' evidence conflict(s) are available for project review.':'No unresolved conflicts.'),...Object.values(data.reliability).map(r=>node('p','Machine estimate reliability: '+r.state.toLowerCase()+' — '+r.summary)),node('p','Technical validity is checked independently. Preference alignment with the result: '+data.preference_alignment.toLowerCase()+'.'));
el('interpretations').replaceChildren();for(let item of data.interpretations){if(data.history.some(h=>JSON.stringify(h.value.interprets)===JSON.stringify(item.evidence_ref)))continue;let box=node('article');box.append(node('p','Veri currently interprets this as: '+item.summary));let b=node('button','Confirm interpretation');b.onclick=()=>save(item.field_id,item.answer,{interprets:item.evidence_ref});box.append(b,node('p','You can edit the declared preference above instead.'));el('interpretations').append(box);}}
async function refresh(force=false){try{if(dirty&&!force)return;let data=await api('/state?context='+encodeURIComponent(el('context').value)+'&object='+encodeURIComponent(el('object').value));if(force||!current||current.revision!==data.revision)render(data);}catch(e){el('error').textContent=e.message;}}
el('object').onchange=()=>{sessionStorage.setItem(key+':object',el('object').value);dirty=false;refresh(true);};
el('context').onchange=()=>{sessionStorage.setItem(key+':context',el('context').value);dirty=false;refresh(true);};el('guidance').oninput=()=>dirty=true;
el('save-guidance').onclick=()=>save('_guidance',el('guidance').value,{raw_text:el('guidance').value,scope:el('object').value?{kind:'OBJECT_SCOPED',context_identity:el('context').value,object_id:el('object').value}:el('context').value?{kind:'CONTEXT_SCOPED',context_identity:el('context').value}:{kind:'GLOBAL'}});
el('reevaluate').onclick=async()=>{try{await api('/reevaluate',{request_id:crypto.randomUUID()});await refresh(true);}catch(e){el('error').textContent=e.message;}};
const savedContext=sessionStorage.getItem(key+':context');if(savedContext)el('context').append(new Option('Context '+savedContext.slice(0,8),savedContext,true,true));
const savedObject=sessionStorage.getItem(key+':object');if(savedObject)el('object').append(new Option(savedObject,savedObject,true,true));
refresh(true);setInterval(()=>{if(!document.hidden)refresh();},5000);
</script></body></html>'''


def make_server(store, access, *, port=0, reevaluate_callback=None):
    """Access maps project IDs to operator-issued tokens (never Agent supplied)."""
    for project_id, token in access.items():
        store._validate_segment(project_id)
        if not isinstance(token, str) or len(token) < 24:
            raise ValueError('PROJECT_ACCESS_TOKEN_TOO_SHORT')
        if not projection(store, project_id)['authority']:
            raise ValueError('PROJECT_OPERATOR_MUST_INITIALIZE_SURFACE')

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Never log authorization tokens or raw user preference text.

        def send(self, status, data, html=False):
            body = data.encode() if html else json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'text/html; charset=utf-8' if html else 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            # Fixed renderer code only; all Agent/user text enters textContent.
            import hashlib, base64
            script = PAGE.split('<script>')[1].split('</script>')[0]
            digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'sha256-"+digest+"'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            try:
                self.end_headers(); self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # A disconnected reader does not roll back a durable submission.

        def route(self, write=False):
            url = urlsplit(self.path)
            parts = unquote(url.path).strip('/').split('/')
            expected_host = '127.0.0.1:'+str(self.server.server_port)
            if self.headers.get('Host') != expected_host:
                raise PermissionError('LOCAL_HOST_REQUIRED')
            if len(parts) not in {3,4} or parts[0]!='projects' or parts[2]!='preferences' or parts[1] not in access:
                raise PermissionError('PROJECT_ROUTE_REJECTED')
            project_id = parts[1]
            endpoint = parts[3] if len(parts)==4 else ''
            if endpoint or write:
                auth = self.headers.get('Authorization','')
                if not hmac.compare_digest(auth, 'Bearer '+access[project_id]):
                    raise PermissionError('PROJECT_AUTHORIZATION_REQUIRED')
            origin = self.headers.get('Origin')
            if origin and origin != 'http://'+expected_host:
                raise PermissionError('CROSS_ORIGIN_REQUEST_REJECTED')
            return project_id, endpoint, parse_qs(url.query)

        def do_GET(self):
            try:
                project_id, endpoint, query = self.route()
                if not endpoint:
                    self.send(200, PAGE, html=True)
                elif endpoint=='state':
                    view = projection(store, project_id, query.get('context',[None])[0], query.get('object',[None])[0])
                    view['history'] = view['history'][-32:]
                    view['pending_count'] = len(view['pending_refs'])
                    view['pending_refs'] = view['pending_refs'][-32:]
                    view['interpretations'] = view['interpretations'][-8:]
                    self.send(200, view)
                else:
                    self.send(404, {'error':'UNKNOWN_ENDPOINT'})
            except PermissionError as exc:
                self.send(403, {'error':str(exc)})
            except (ValueError, OSError) as exc:
                self.send(400, {'error':type(exc).__name__})

        def do_POST(self):
            try:
                project_id, endpoint, _ = self.route(write=True)
                if self.headers.get('Content-Type','').split(';')[0] != 'application/json':
                    raise ValueError('JSON_REQUIRED')
                length = int(self.headers.get('Content-Length','0'))
                if not 0 < length <= 16384:
                    raise ValueError('PAYLOAD_SIZE_REJECTED')
                payload = json.loads(self.rfile.read(length))
                authority = projection(store, project_id)['authority']
                if endpoint=='evidence':
                    reference = submit(store, project_id, payload, authority=authority)
                elif endpoint=='reevaluate' and set(payload)=={'request_id'}:
                    reference = reevaluate(store, project_id, payload['request_id'], authority=authority,
                        callback=reevaluate_callback)
                else:
                    raise ValueError('UI_WRITE_NOT_DECLARED')
                self.send(200, {'evidence_ref':reference, 'status':'Pending Re-evaluation'})
            except PermissionError as exc:
                self.send(403, {'error':str(exc)})
            except (ValueError, TypeError, KeyError, OSError) as exc:
                self.send(400, {'error':str(exc) if isinstance(exc,ValueError) else type(exc).__name__})

    import socket
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler, bind_and_activate=False)
    try:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            server.allow_reuse_address = False
            server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        server.server_bind(); server.server_activate()
        return server
    except BaseException:
        server.server_close()
        raise


def main():
    import argparse, os
    from cgkn.state.store import FileRunStore
    from cgkn.state.project_evidence import initialize
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', required=True); parser.add_argument('--project', required=True)
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    token = os.environ.get('VERI_PROJECT_UI_TOKEN', '')
    store = FileRunStore(args.store)
    initialize(store, args.project)
    server = make_server(store, {args.project:token}, port=args.port)
    print(f'Project entry: http://127.0.0.1:{server.server_port}/projects/{args.project}/preferences', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
