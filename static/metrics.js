'use strict';
const reportMetrics=Object.freeze({
 count:v=>typeof v==='number'&&Number.isSafeInteger(v)&&v>=0,
 sum(rows,key){return rows.length&&rows.every(r=>this.count(r[key]))?rows.reduce((n,r)=>n+r[key],0):null},
 rate(a,b){return typeof a==='number'&&Number.isFinite(a)&&a>=0&&typeof b==='number'&&Number.isFinite(b)&&b>0&&a<=b?a/b*100:null},
 bounce(rows){return rows.length&&rows.every(r=>r.delivery_classification_complete===true)?this.rate(this.sum(rows,'confirmed_hard_bounces'),this.sum(rows,'sent')):null},
 campaignDay(value){const raw=String(value||'');const d=new Date(/[zZ]$|[+-]\d\d:\d\d$/.test(raw)?raw:raw.replace(' ','T')+'Z');return Number.isNaN(d.getTime())?null:new Date(d.getTime()+5*3600000).toISOString().slice(0,10)},
});
if(typeof module!=='undefined')module.exports=reportMetrics;
