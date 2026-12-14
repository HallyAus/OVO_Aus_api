// Standalone local card. No OVO login, outgoing requests or service calls.
import { mount } from './compare-20261214.mjs';
class OVOComparison extends HTMLElement {
  setConfig(config) {
    this.config = config;
    const shadow = this.shadowRoot || this.attachShadow({mode:'open'});
    const style = document.createElement('link');
    style.rel='stylesheet';
    style.href=new URL('./compare-20261214.css',import.meta.url).href;
    const card = document.createElement('ha-card');
    const root = document.createElement('div');
    root.className='cc-host';
    card.append(root);
    shadow.replaceChildren(style,card);
    this.refresh = mount(root,true,config.inputs);
    this.previous = null;
    if (this.current) this.hass=this.current;
  }
  set hass(value) {
    this.current=value;
    if (!this.refresh) return;
    const sensors = Object.entries(value.states)
      .filter(([id,e])=>id.startsWith('sensor.')&&['Wh','kWh'].includes(e.attributes.unit_of_measurement))
      .map(([id,e])=>[id,e.state,e.attributes.unit_of_measurement]);
    const snapshot=JSON.stringify(sensors);
    if(this.previous===snapshot)return;
    this.previous=snapshot;
    this.refresh(value,this.config.sensors);
  }
  getCardSize(){return 34;}
}
if(!customElements.get('ovo-comparison'))customElements.define('ovo-comparison',OVOComparison);
