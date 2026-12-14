// Used by the public calculator and the optional local Home Assistant card.
// Money inputs are cents. All usage belongs to one period and one grid meter.
export function compare(v) {
  for (const key of Object.keys(example)) {
    if (!Number.isFinite(v[key]) || v[key] < 0 || v[key] > 1e7)
      throw Error('Fill in every field with a valid non-negative number.');
  }
  if (!Number.isInteger(v.days) || v.days < 1 || v.days > 366)
    throw Error('Choose between 1 and 366 whole days.');
  if (v.efficiency < 1 || v.efficiency > 100)
    throw Error('Battery efficiency must be between 1% and 100%.');
  if (![0, 60, 120].includes(v.credit)) throw Error('Choose a valid referral option.');
  const standard = v.imports - v.free - v.ev;
  if (standard < -1e-8) throw Error('Free and overnight kWh must fit within total imports.');
  const delivered = v.battery * v.efficiency / 100;
  const remaining = standard - v.move - delivered;
  if (remaining < -1e-8) throw Error('Reduce the shift or battery charge. They exceed the remaining paid usage.');
  const current = (v.currentSupply*v.days + v.imports*v.currentRate - v.exports*v.currentFit)/100;
  const overnight = v.ev*v.evRate/100;
  const daily = v.supply*v.days/100;
  const exports = v.exports*v.fit/100;
  const base = Math.max(0,standard)*v.rate/100 + overnight + daily - exports;
  const saving = (v.move + delivered)*v.rate/100;
  const proposed = base - saving;
  const factor = 365/v.days;
  const credit = Math.min(v.credit, Math.max(0, proposed*factor));
  return { current, proposed, base, daily, exports, overnight, delivered, saving,
    free: v.free + v.move + v.battery, standard: Math.max(0,remaining),
    annual: (current-proposed)*factor, first: (current-proposed)*factor + credit, credit };
}
export const example = {days:30, imports:450, exports:140, free:80, ev:90,
  currentSupply:110, currentRate:30, currentFit:5, supply:125, rate:36,
  evRate:8, fit:3, move:30, battery:0, efficiency:90, credit:0};
const sections = [
  ['Your meter', 'Use the same dates for every field. Count each imported kWh once.', [
    ['days','Days covered','days'],['imports','Grid import','kWh'],['exports','Solar export','kWh'],
    ['free','Already in the free window','kWh'],['ev','Overnight EV charging','kWh']]],
  ['Current retailer', 'For multiple rates, divide usage charges in cents by imported kWh. Exclude supply, credits and discounts that expire.', [
    ['currentSupply','Supply','c/day'],['currentRate','Average import','c/kWh'],['currentFit','Feed-in credit','c/kWh']]],
  ['Your OVO quote', 'Use GST-inclusive rates. Average the remaining paid periods by usage. Enter zero free kWh and zero shifts if there is no free window. Without an EV rate, include charging in regular usage and enter zero overnight EV kWh.', [
    ['supply','Supply','c/day'],['rate','Other paid import','c/kWh'],['evRate','Overnight EV rate','c/kWh'],['fit','Feed-in credit','c/kWh']]],
  ['What could you move?', 'Only move paid imports outside the EV window. Battery input is extra free grid charging used later in place of paid imports. Keep exports unchanged.', [
    ['move','Appliances to free hours','kWh'],['battery','Extra battery input','kWh'],['efficiency','Round-trip efficiency','%']]]
];
const money = n => new Intl.NumberFormat('en-AU',{style:'currency',currency:'AUD'}).format(Math.abs(n)<0.005?0:n);
const kwh = n => n.toLocaleString('en-AU',{maximumFractionDigits:2})+' kWh';
const delta = n => money(Math.abs(n))+(Math.abs(n)<0.005?' difference':n<0?' more':' less');
export function mount(root, local=false, overrides={}) {
  const initial = {...example,...overrides};
  const sensorKeys = ['imports','exports','free','ev'];
  const fields = sections.map(([name,hint,inputs],i)=>`
    <fieldset><legend><b>0${i+1}</b>${name}</legend><p>${hint}</p><div class="cc-grid">
    ${inputs.map(([id,label,unit])=>`<div><label for="${id}">${label}</label>
      <div class="cc-value"><input type="number" id="${id}" name="${id}" required min="0" step="${id==='days'?'1':'any'}" inputmode="decimal" aria-describedby="u-${id}"><small id="u-${id}">${unit}</small></div>
      ${local&&sensorKeys.includes(id)?`<select aria-label="${label} energy sensor" data-target="${id}"><option value="">Manual input</option></select>`:''}</div>`).join('')}
    </div></fieldset>`).join('');
  root.innerHTML = `<div class="cc-layout"><div class="cc-controls">
    <div class="cc-tools"><strong>Comparison inputs</strong><button type="button">Reset inputs</button></div>
    ${fields}
    <label for="credit">Optional first-year bill credit</label>
    <select id="credit"><option value="0">No referral credit</option><option value="120">EV Plan or EV Plan +100% · $120</option><option value="60">Other eligible market plan · $60</option></select>
    <p>Choose a credit only if eligible. Monthly instalments over 12 months. Cannot be combined with a welcome credit.</p></div>
    <div class="cc-output"><p class="cc-tag">Illustrative annual difference</p>
      <p class="cc-error" role="alert" hidden></p>
      <div class="cc-result" aria-live="polite" aria-atomic="true"></div>
      <p class="cc-note">Example rates are fictional. Replace all inputs with your own figures. Estimates assume the same usage every day of the year.</p>
      ${local?'':'<a href="https://www.ovoenergy.com.au/refer/daniel16485" rel="sponsored nofollow noopener">Get my OVO quote ↗</a><small>Daniel may receive a referral credit too.</small>'}
    </div></div>`;
  const field = k=>root.querySelector('#'+k);
  const result = root.querySelector('.cc-result');
  const error = root.querySelector('.cc-error');
  let ha, keys=null;
  function update() {
    const v={};
    for(const k of Object.keys(example)) v[k]=field(k).value===''?NaN:Number(field(k).value);
    try {
      const r=compare(v);
      const lines=[['Current retailer',money(r.current)],['OVO before shifts',money(r.base)],['OVO after shifts',money(r.proposed)],
        ['Supply included',money(r.daily)],['Feed-in credit',money(r.exports)],['Overnight EV cost',money(r.overnight)],
        ['Free imports after shifts',kwh(r.free)],['Battery delivered',kwh(r.delivered)],['Shift benefit',money(r.saving)]];
      result.innerHTML=`<strong>${delta(r.annual)}</strong><p>At ongoing rates, before any referral</p>
      <div class="cc-first">First year including ${money(r.credit)} credit <b>${delta(r.first)}</b></div>
      <h3>Your ${v.days}-day period</h3><dl>${lines.map(([k,n])=>`<div><dt>${k}</dt><dd>${n}</dd></div>`).join('')}</dl>`;
      error.hidden=true;
    } catch(e) {
      result.replaceChildren();
      error.hidden=false;
      error.textContent=e.message;
    }
  }
  const selectors = Array.from(root.querySelectorAll('[data-target]'));
  function sync() {
    for(const sel of selectors){
      const f=field(sel.dataset.target);
      f.readOnly=!!sel.value;
      if (sel.value) {
        const entity=ha?.states[sel.value];
        const u=entity?.attributes?.unit_of_measurement;
        const n=entity?.state;
        f.value=['Wh','kWh'].includes(u)&&n?.trim()&&Number.isFinite(Number(n))?Number(n)/(u==='Wh'?1000:1):'';
      }
    }
    update();
  }
  const reset=()=>{
    selectors.forEach(sel=>sel.value='');
    for(const k of Object.keys(example)) field(k).value=initial[k];
    sync();
  };
  root.querySelector('button').addEventListener('click',reset);
  root.addEventListener('input',sync);
  reset();
  return (hass,defaults={})=>{
    ha=hass;
    const ids=Object.keys(ha.states).filter(k=>k.startsWith('sensor.')&&['Wh','kWh'].includes(ha.states[k].attributes.unit_of_measurement)).sort();
    const signature=ids.join('|');
    if(keys!==signature) {
      for(const sel of selectors) {
        const selected=keys===null?defaults[sel.dataset.target]||'':sel.value;
        sel.options.length=1;
        for(const id of ids) sel.add(new Option(id,id));
        if(selected&&!ids.includes(selected)) sel.add(new Option('Unavailable sensor',selected));
        sel.value=selected;
      }
      keys=signature;
    }
    sync();
  };
}
if (typeof document !== 'undefined') {
  const root=document.querySelector('#comparison');
  if(root && root.classList.contains('ovo-comparison')) mount(root);
}
