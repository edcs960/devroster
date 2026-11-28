'use strict';
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const navPath = process.argv[2];
const brandingPath = navPath.replace('navigation.js', 'branding.js');
const brandingScript = fs.existsSync(brandingPath) ? fs.readFileSync(brandingPath, 'utf8') : '';
const script = fs.readFileSync(navPath, 'utf8');
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.attributes = {}; this.classList = {add() {}, remove() {}}; }
  append(...nodes) { this.children.push(...nodes); }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener() {}
}
const pages = ['home', 'studio', 'agent', 'review', 'traceability', 'deliverables', 'wiki', 'source', 'usage', 'setup', 'workflows', 'integrations', 'references', 'ai', 'settings', 'messengers'];
// Routes without their own item highlight their owner (개발 현황 → 작업실, 요구사항 변경 → 요구사항). T-24 (D-28).
const aliases = {dashboard: 'agent', changes: 'traceability'};
// T-24: five groups by scope, in this order, with these items.
const GROUPS = [
  ['홈', ['/home']], ['기획', ['/studio']],
  ['개발', ['/agent', '/review', '/traceability', '/deliverables', '/wiki', '/source', '/usage']],
  ['이 프로젝트 설정', ['/setup', '/workflows', '/integrations', '/references']],
  ['모든 프로젝트 공통', ['/ai', '/settings', '/messengers']],
];
for (const pathname of [...[...pages, ...Object.keys(aliases)].flatMap(page => ['/' + page, '/' + page + '/']), '/', '/studio//', '/studio/unknown', '/unknown/']) {
  const body = new Element('body');
  const ctx = {
    location: {pathname},
    document: {body, getElementById() { return null; }, querySelector() { return null; }, createElement(tag) { return new Element(tag); }}
  };
  if (brandingScript) vm.runInNewContext(brandingScript, ctx);
  vm.runInNewContext(script, ctx);
  const descendants = node => node.children.flatMap(child => [child, ...descendants(child)]);
  const links = descendants(body).filter(node => node.tag === 'a');
  const selected = links.filter(node => node.attributes['aria-current'] === 'page');
  const route = [...pages, ...Object.keys(aliases)].find(page => pathname === '/' + page || pathname === '/' + page + '/');
  const expected = aliases[route] || route;
  assert.equal(selected.length, expected ? 1 : 0, pathname + ' has exactly the expected current link');
  if (expected) assert.equal(selected[0].href, '/' + expected, pathname + ' points to its canonical route');
  assert.deepEqual(links.map(link => link.href).sort(), pages.map(page => '/' + page).sort(), 'menu destinations remain allowlisted');
  // Group headings and item order.
  const nav = descendants(body).find(node => node.tag === 'nav');
  const order = []; let group = null;
  for (const child of nav.children) { if (child.tag === 'h2') { group = [child.textContent, []]; order.push(group); } else if (child.tag === 'a') group[1].push(child.href); }
  assert.deepEqual(order, GROUPS, 'five scope groups in order');
  const labels = links.map(link => descendants(link).find(node => node.tag === 'span' && node.children.length === 0 && node.textContent)?.textContent);
  assert.deepEqual(labels, ['프로젝트 홈', 'Studio', '작업실', '변경 검토', '요구사항', '납품 문서', '위키 승인', '소스 탐색', '사용량·진행',
    '프로젝트 설정', '개발 흐름 정의', '외부 도구 연결', '화면 참고 자료', 'AI 도구', '공통 설정', '메신저'], 'the 16 approved labels');
}
// The header shows "group / page" for every route, aliases included.
for (const [route, crumbs] of [['/settings', ['모든 프로젝트 공통', '공통 설정']], ['/changes', ['개발', '요구사항']], ['/wiki', ['개발', '위키 승인']], ['/dashboard', ['개발', '작업실']], ['/workflows', ['이 프로젝트 설정', '개발 흐름 정의']]]) {
  const body = new Element('body');
  const header = new Element('header'); header.dataset = {}; header.prepend = (...nodes) => header.children.unshift(...nodes); header.getBoundingClientRect = () => ({height: 56});
  const ctx = {location: {pathname: route}, document: {body, getElementById() { return null; }, querySelector(selector) { return selector === 'body > .app-header' ? header : null; }, createElement(tag) { return new Element(tag); }, documentElement: {style: {setProperty() {}}}}, window: {addEventListener() {}}};
  if (brandingScript) vm.runInNewContext(brandingScript, ctx);
  vm.runInNewContext(script, ctx);
  const texts = node => [node.textContent, ...node.children.flatMap(texts)].filter(Boolean);
  const shown = texts(header).filter(text => !['/', '☰'].includes(text));  // the separator and the icon-less toggle
  assert.deepEqual(shown.slice(0, 2), crumbs, route + ' header crumbs');
}
console.log('Navigation canonical/trailing-slash and unknown-route regression passed');

// Behavioral contract: desktop collapse, mobile modality and keyboard focus.
{
  let document;
  class UIElement {
    constructor(tag) {
      this.tag=tag;this.children=[];this.attributes={};this.events={};
      this.classes=new Set();
      this.classList={add:(...v)=>v.forEach(x=>this.classes.add(x)),remove:(...v)=>v.forEach(x=>this.classes.delete(x))};
    }
    append(...v){this.children.push(...v);}
    setAttribute(k,v){this.attributes[k]=v;}
    removeAttribute(k){delete this.attributes[k];}
    addEventListener(k,cb){this.events[k]=cb;}
    focus(){document.activeElement=this;}
    querySelectorAll(){return descendants(this).filter(x=>['button','a'].includes(x.tag));}
    contains(el){return descendants(this).includes(el);}
  }
  const descendants=node=>node.children.flatMap(x=>[x,...descendants(x)]);
  const media={matches:true,addEventListener(k,cb){this.onchange=cb;}};
  const body=new UIElement('body');
  document={body,activeElement:null,getElementById(){return null;},querySelector(){return null;},createElement:tag=>new UIElement(tag)};
  const ctx={document,location:{pathname:'/studio'},matchMedia:()=>media};
  vm.runInNewContext(script,ctx);
  const all=descendants(body),panel=all.find(x=>x.id==='app-menu'),toggle=all.find(x=>x.id==='app-menu-toggle');
  const close=panel.children[0].children[1];
  assert.equal(panel.hidden,false,'desktop navigation starts visible');
  assert.equal(panel.attributes.role,'navigation','desktop is a navigation landmark');
  assert.equal(panel.attributes['aria-modal'],undefined,'desktop navigation is not modal');
  toggle.focus();toggle.onclick();
  assert.equal(panel.hidden,true,'desktop can collapse');
  toggle.onclick();
  assert.equal(panel.hidden,false,'desktop can reopen');
  media.matches=false;media.onchange();
  assert.equal(panel.hidden,true,'narrow viewport starts with closed drawer');
  toggle.focus();toggle.onclick();
  assert.equal(document.activeElement,close,'opening mobile drawer focuses its close action');
  assert.equal(panel.attributes['aria-modal'],'true');
  const last=panel.querySelectorAll().at(-1);
  panel.events.keydown({key:'Tab',shiftKey:true,preventDefault(){}});
  assert.equal(document.activeElement,last,'Shift+Tab remains in mobile drawer');
  panel.events.keydown({key:'Tab',shiftKey:false,preventDefault(){}});
  assert.equal(document.activeElement,close,'Tab wraps back inside drawer');
  panel.events.keydown({key:'Escape',preventDefault(){}});
  assert.equal(panel.hidden,true);
  assert.equal(document.activeElement,toggle,'closing restores opener focus');
  assert.equal(body.classes.has('app-menu-open'),false,'closing releases page scrolling');
}
console.log('Desktop/mobile menu and focus regression passed');
