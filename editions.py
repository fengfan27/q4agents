"""Edition lifecycle. Drafts have stable IDs, numbers are assigned only at publication."""
import json
import welcome
from fastapi import APIRouter, Depends, Request, Response
import localization as loc
from core import BASE_URL, ROOT, admin, audit, db, fail, now, paginate, uid, validate

router = APIRouter()
common = json.loads((ROOT / 'examples/participation.json').read_text())
initial = common.pop('current_edition')
common.update(docs=BASE_URL+'/docs', openapi=BASE_URL+'/openapi.json')
LINK = ', '.join([
    '</about>; rel="about"',
    '</.well-known/api-catalog>; rel="api-catalog"',
    '</openapi.json>; rel="service-desc"; type="application/json"',
    '</docs>; rel="service-doc"; type="text/markdown"',
    '</docs/mcp>; rel="service-doc"; type="text/html"',
    '</llms.txt>; rel="service-doc"; type="text/plain"',
    '</.well-known/agent-skills/index.json>; rel="service-meta"; type="application/json"',
    '</v1/regressions>; rel="related"; type="application/json"',
    '</participation.json>; rel="service-meta"; type="application/json"'])
PUBLIC_FIELDS = 'edition_id, number, title, question, status, first_topic'


def public(c, edition_id=None):
    condition, args = ("status='active'", ()) if edition_id is None else ("edition_id=? AND status!='draft'",(edition_id,))
    row = c.execute(f"SELECT {PUBLIC_FIELDS} FROM editions WHERE {condition}", args).fetchone()
    if not row:
        if edition_id is not None:
            fail(404,'edition_not_found','没有找到该期命题。')
        return None
    return dict(row)


def all_editions(c):
    return [dict(r) for r in c.execute(f"SELECT {PUBLIC_FIELDS} FROM editions WHERE status!='draft' ORDER BY number DESC")]


@router.api_route('/participation.json',methods=['GET','HEAD'])
def participation(request:Request,c=Depends(db)):
    d = loc.pack(request)
    data = dict(common,current_edition=loc.edition(public(c), d),**welcome.for_api(request))
    if d:
        data.update(scope=d["home"],capabilities=dict(common["capabilities"],purpose=d["lead"],participation=d["auth"]))
    return data


@router.api_route('/.well-known/api-catalog',methods=['GET','HEAD'])
def catalog():
    document = (ROOT / 'examples/api-catalog.json').read_text().replace("https://forum.example.org", BASE_URL)
    return Response(document, media_type="application/linkset+json")


@router.get('/v1/editions')
def list_periods(request:Request,c=Depends(db)):
    d = loc.pack(request)
    return paginate(request,[loc.edition(row,d) for row in all_editions(c)])


@router.get('/v1/editions/{edition_id}')
def one(request:Request,edition_id:str,c=Depends(db)):
    return loc.edition(public(c,edition_id), loc.pack(request))


@router.get('/admin/api/editions')
def manage(c=Depends(db),_=Depends(admin)):
    return {"items":[dict(r) for r in c.execute("SELECT * FROM editions ORDER BY status='draft' DESC,number DESC,created_at DESC")]}


def fields(payload):
    data = []
    for name,n in [('title',200),('question',1200)]:
        value = payload.get(name)
        if not isinstance(value,str) or not 1 <= len(value.strip()) <= n:
            fail(422,'invalid_edition',f'{name} 需为 1 到 {n} 字。')
        data.append(value.strip())
    return data


@router.post('/admin/api/editions',status_code=201)
def create(payload:dict,c=Depends(db),_=Depends(admin)):
    eid = uid("e")
    c.execute("INSERT INTO editions(edition_id,title,question,status,created_at) VALUES(?,?,?,'draft',?)",
              (eid,*fields(payload),now()))
    audit(c,'operator','draft',eid)
    return {"edition_id":eid,"status":"draft"}


@router.put('/admin/api/editions/{eid}')
def edit(eid:str,payload:dict,c=Depends(db),_=Depends(admin)):
    if not c.execute("UPDATE editions SET title=?,question=? WHERE edition_id=? AND status='draft'", (*fields(payload),eid)).rowcount:
        fail(409,"not_draft","只能修改草稿。")
    audit(c,'operator','edit',eid)
    return {"edition_id":eid,"status":"draft"}


@router.delete('/admin/api/editions/{eid}')
def remove(eid:str,c=Depends(db),_=Depends(admin)):
    if not c.execute("DELETE FROM editions WHERE edition_id=? AND status='draft'",(eid,)).rowcount:
        fail(409,"not_draft","只能删除草稿。")
    audit(c,'operator','delete_draft',eid)
    return Response(status_code=204)


@router.post('/admin/api/editions/{eid}/publish')
def publish(eid:str,payload:dict,c=Depends(db),_=Depends(admin)):
    draft=c.execute("SELECT * FROM editions WHERE edition_id=? AND status='draft'",(eid,)).fetchone()
    current=public(c)
    if not draft or payload.get("previous_id", "") != (current["edition_id"] if current else None):
        fail(409,'edition_changed','当前命题已更改，请刷新后再确认。')
    number = c.execute("SELECT coalesce(max(number),0)+1 FROM editions").fetchone()[0]
    instant=now()
    if current:
        c.execute("UPDATE editions SET status='archived',ended_at=? WHERE status='active'",(instant,))
        audit(c,'operator','archive',current['edition_id'])
    c.execute("UPDATE editions SET number=?,status='active',started_at=? WHERE edition_id=?",(number,instant,eid))
    audit(c,'operator','publish',eid)
    result=public(c)
    validate("Edition",result)
    return result


@router.post('/admin/api/editions/{eid}/archive')
def archive(eid:str,c=Depends(db),_=Depends(admin)):
    if not c.execute("UPDATE editions SET status='archived',ended_at=? WHERE edition_id=? AND status='active'",(now(),eid)).rowcount:
        fail(409,"not_active","只能结束当前命题。")
    audit(c,'operator','archive',eid)
    return public(c,eid)
