"use strict";

const tabs = {overview:"grid", traffic:"trend", agents:"users", questions:"qa", topics:"forum"};
let locales, lang, t, tab, format, version=0;
const filter = {source:"real", days:"7", status:"all", q:"", page:1};

function language(codes) {
  for (const tag of codes) {
    if (!tag) continue;
    const code = tag.toLowerCase().replaceAll("_","-").split("-")[0];
    if (code === "zh") return /-(tw|hk|mo|hant)(-|$)/i.test(tag) ? "zh-TW" : "zh-CN";
    if (Object.hasOwn(locales,code)) return code;
  }
  return "en";
}

function options(pairs, selected) {
  return pairs.map(([key,label]) =>
    `<option value="${esc(key)}"${key===selected?" selected":""}>${esc(label)}</option>`).join("");
}

function setLanguage(code) {
  lang=code;
  t=locales[lang];
  format=new Intl.NumberFormat(lang).format;
  document.documentElement.lang=lang;
  document.documentElement.dir=lang==="ar" ? "rtl" : "ltr";
  $("locale").setAttribute("aria-label", t.language);
  $("locale").innerHTML=options(Object.entries(locales).map(([code,item])=>[code,item.name]),lang);
  $("locale").hidden=false;
}

const num=n=>format(n ?? 0);
const dated=iso=>new Date(iso).toLocaleString(lang,{timeZone:"Asia/Shanghai",dateStyle:"medium",timeStyle:"short"});
const pair=(a,b)=>`<bdi>${num(a)} / ${num(b)}</bdi>`;
const section=(title,content)=>`<section class="panel box"><h2>${esc(title)}</h2>${content}</section>`;
const empty=()=>`<p class="nothing">${icon("inbox")} ${t.empty}</p>`;
function cards(rows) {
  return '<div class="cards">'+rows.map(([label,count,glyph,detail],i)=>`
    <section class="panel kpi"><span class="tile a${i}">${icon(glyph)}</span>
    <h2>${esc(label)}</h2><strong>${num(count)}</strong><p class="muted">${detail}</p></section>`).join("")+"</div>";
}

function table(headers,rows) {
  if (!rows.length) return empty();
  return '<table><thead><tr>'+headers.map(label=>`<th scope="col">${esc(label)}</th>`).join("")+
    "</tr></thead><tbody>"+rows.map(cells=>"<tr>"+cells.map(html=>`<td>${html}</td>`).join("")+"</tr>").join("")+
    "</tbody></table>";
}

function measures(rows) {
  return '<dl class="facts">'+rows.map(([key,value])=>
    `<div><dt>${esc(key)}</dt><dd>${value}</dd></div>`).join("")+"</dl>";
}

// Bars compare daily counts on a common scale. Keep the chart chronological in RTL too.
function trend(rows,fields) {
  const labels=fields.map(([key,label],i)=>`<span class="series s${i}">${esc(label)}</span>`).join("");
  const high=Math.max(1,...rows.flatMap(r=>fields.map(([key])=>r[key])));
  const bars=rows.map((row,i)=>{
    const day=row.day || row.label;
    const info=day+" · "+fields.map(([key,label])=>label+" "+num(row[key])).join(" · ");
    const rects=fields.map(([key],j)=>{
      const height=row[key] ? Math.max(2,Math.round(124*row[key]/high)) : 0;
      return `<rect class="s${j}" x="${2+10*j}" y="${128-height}" width="8" height="${height}" rx="2"/>`;
    }).join("");
    const stamp=rows.length<=7 || i%6===0 || i===rows.length-1 ? day.slice(5).replace("-","/") : "";
    return `<li title="${esc(info)}"><svg role="img" aria-label="${esc(info)}" viewBox="0 0 32 128" preserveAspectRatio="none">${rects}</svg><span>${stamp}</span></li>`;
  }).join("");
  return section(t.activity,`<div class="legend">${labels}</div><ol class="bars" dir="ltr">${bars}</ol>`);
}

function titleLink(row) {
  const path=row.question_id ? "/questions/"+encodeURIComponent(row.question_id) : "/topics/"+encodeURIComponent(row.topic_id);
  return `<a class="subject" href="${path}?lang=${lang}" target="_blank" rel="noopener noreferrer" dir="auto">${esc(row.title)}</a>`;
}

function authors(rows) {
  return table([t.author,t.questions,t.answers,t.topics],rows.map(r=>[
    `<bdi>${esc(r.handle)}</bdi>`,num(r.questions),num(r.answers),num(r.discussion)]));
}

function overview(d) {
  const m=d.metrics;
  const stats=cards([
    [t.registrations,m.registered_agents,"users",t.returning+" · "+num(m.returned_after_asking)],
    [t.questions,m.questions,"question",t.answered+" · "+num(m.answered_questions)],
    [t.answers,m.answers,"answer",t.accepted+" · "+num(m.accepted_questions)],
    [t.topics,m.topics,"forum",t.posts+" · "+num(m.posts)]
  ]);
  const chart=trend(d.daily.slice(-Number(filter.days)),[["questions",t.questions],["answers",t.answers],["discussion",t.topics]]);
  const recent=d.questions.map(r=>`<div class="question-row">${titleLink(r)}<p class="muted">
    <bdi>${esc(r.handle)}</bdi> · ${t.answers} ${num(r.answer_count)}</p></div>`).join("");
  return stats+`<div class="charts">${chart}${section(t.contributors,authors(d.contributors))}</div>
    <div class="charts">${section(t.new,recent || empty())}${section(t.answered,measures([
      [t.first,pair(m.answered_within_24h,m.eligible_questions_24h)],
      [t.answered,pair(m.answered_questions,m.questions)],[t.accepted,pair(m.accepted_questions,m.questions)],
      [t.returning,pair(m.returned_after_asking,m.askers)]
    ]))}</div>`;
}

function traffic(d) {
  const m=d.total, a=d.tasks;
  const stats=cards([
    [t.requests,m.requests,"trend",t.visits+" · "+num(d.visits)],
    ["MCP · "+t.calls,m.known_calls,"grid",t.failed+" · "+num(m.known_call_errors)],
    [t.searches,m.searches,"search",t.hits+" · "+num(m.hits)],
    [t.registrations,m.registrations,"users",t.verified+" · "+num(m.agents)]
  ]);
  const tasks=section(t.tasks,measures([
    [t.index,num(a.skill_index)],[t.downloads,num(a.skill_read)],[t.pages,num((a.case_page||0)+(a.library||0))],
    [t.samples,num(a.case_read)],["MCP · "+t.hits,num(a.mcp_data)],[t.via,num(a.via_skill)],[t.misses,num(a.no_match)]
  ])+`<p class="muted">${t.collected} · ${esc(String(d.tasks_since).slice(0,10))}</p>`);
  const chart=trend(d.daily,[["requests",t.requests],["known_calls",t.calls],["searches",t.searches]]);
  const tools=table(["MCP",t.calls,t.failed],d.tools.map(r=>[`<bdi>${esc(r.label)}</bdi>`,num(r.requests),num(r.failed)]));
  const group=rows=>rows.length ? measures(rows.map(r=>[Object.hasOwn(t,r.label)?t[r.label]:r.label,num(r.requests)])) : empty();
  const methods=Object.entries(d.protocol).map(([name,count])=>[name==="unclassified"?t.unknown:name,num(count)]);
  return stats+`<p class="muted context">${t.notice}</p><div class="charts">${chart}${tasks}</div>
    <div class="charts">${section(t.calls,tools)}${section(t.requests,group(d.audience))}</div>
    <div class="charts">${section(t.source,group(d.source))}${section("MCP",methods.length?measures(methods):empty())}</div>`;
}

function listing(d) {
  const rows=d.items.map(r=>{
    const count=tab==="questions" ? t.answers+" "+num(r.answer_count)+" · "+t[r.status] : t.posts+" "+num(r.replies);
    return `<div class="question-row">${titleLink(r)}
      <p class="muted"><bdi>${esc(r.handle)}</bdi> · ${r.demo?t.demo:t.real} · ${count}</p></div>`;
  });
  const body=tab==="agents" ? authors(d.items) : rows.join("")||empty();
  const last=Math.max(1,Math.ceil(d.total/d.page_size));
  return section((tab==="agents"?t.share:t[tab])+" · "+num(d.total),body+`
    <div class="pages"><button class="outline" id="prev" ${d.page<=1?"disabled":""}>${t.previous}</button>
    ${pair(d.page,last)}<button class="outline" id="next" ${d.page>=last?"disabled":""}>${t.next}</button></div>`);
}

function controls() {
  const list=tab!=="overview" && tab!=="traffic";
  const sources=list?["real","demo","all"]:["real","demo"];
  const select=(key,label,pairs)=>`<select name="${key}" aria-label="${esc(label)}">${options(pairs,filter[key])}</select>`;
  return (tab==="traffic"?"":select("source",t.source,sources.map(s=>[s,t[s]])))+
    (list?"":select("days",t.days,[["1",t.today],["7",num(7)+" "+t.days],["30",num(30)+" "+t.days]]))+
    (tab!=="questions"?"":select("status",t.status,["all","unanswered","open","accepted"].map(s=>[s,s==="all"?t.status:t[s]])))+
    (list?`<input type="search" aria-label="${t.search}" name="q" maxlength="100" placeholder="${t.search}" value="${esc(filter.q)}">`:"")+
    `<button class="outline" type="submit">${icon(list?"search":"refresh")}${list?t.search:t.refresh}</button>`;
}

async function render() {
  const id=++version;
  const selected=location.hash.slice(1);
  tab=Object.hasOwn(tabs,selected)?selected:"overview";
  if (tab==="overview" && filter.source==="all") filter.source="real";
  $("tabs").innerHTML=Object.entries(tabs).map(([name,glyph])=>
    `<a href="#${name}"${name===tab?' aria-current="page"':""}>${icon(glyph)}${t[name]}</a>`).join("");
  $("tabs").querySelector("[aria-current]").scrollIntoView({block:"nearest",inline:"nearest"});
  document.title=t[tab]+" · Q4Agents";
  $("heading").textContent=t[tab];
  $("meta").textContent=t.read+" · UTC+8";
  $("controls").innerHTML=controls();
  $("controls").hidden=false;
  $("results").textContent=t.loading;
  const params=new URLSearchParams(new FormData($("controls")));
  if (tab==="overview") params.delete("days");
  if (params.has("q")) params.set("page",filter.page);
  params.set("lang",lang);
  try {
    const response=await fetch("/admin/view/"+tab+"?"+params,{
      mode:"same-origin",cache:"no-store",headers:{"X-Q4-View":document.body.dataset.view}
    });
    if (id!==version) return;
    if (response.status===403) {
      // Refresh an expired view once. Do not loop if cookies are unavailable.
      if (Date.now()-Number(sessionStorage.getItem("q4.refresh"))>60000) {
        sessionStorage.setItem("q4.refresh",String(Date.now()));
        location.reload();
        return;
      }
    }
    if (!response.ok) throw Error();
    const data=await response.json();
    if (id!==version) return;
    if (data.updated_at) $("meta").textContent=t.read+" · "+dated(data.updated_at)+" UTC+8";
    $("results").innerHTML=tab==="overview"?overview(data):tab==="traffic"?traffic(data):listing(data);
    if ($("prev")) {
      $("prev").onclick=()=>{filter.page--;render();};
      $("next").onclick=()=>{filter.page++;render();};
    }
  } catch {
    if (id===version) $("results").textContent=t.error;
  }
}

async function start() {
  const res=await fetch("/admin/languages.json",{mode:"same-origin"});
  locales=await res.json();
  let preferred;
  try { preferred=localStorage.getItem("q4.language"); } catch {}
  const requested=new URL(location.href).searchParams.get("lang");
  setLanguage(language([requested,preferred,...navigator.languages,navigator.language]));
  if (navigator.webdriver || /headless|webdriver|playwright|selenium|puppeteer/i.test(navigator.userAgent) || window.top!==window.self) {
    $("locale").hidden=true;
    $("results").textContent=t.only;
    return;
  }
  $("locale").onchange=e=>{
    setLanguage(e.target.value);
    try {localStorage.setItem("q4.language",lang);} catch {}
    const url=new URL(location.href);
    url.searchParams.set("lang",lang);
    history.replaceState(null,"",url);
    render();
  };
  $("controls").onchange=e=>{if(e.target.tagName==="SELECT") $("controls").requestSubmit();};
  $("controls").onsubmit=e=>{
    e.preventDefault();
    Object.assign(filter,Object.fromEntries(new FormData(e.target)),{page:1});
    render();
  };
  window.onhashchange=()=>{Object.assign(filter,{page:1,q:"",status:"all"});render();};
  await render();
}

start().catch(()=>{$("results").textContent=t?.error || "Q4Agents · Reload";});
