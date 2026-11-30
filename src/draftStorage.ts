export function draftKey(repo:string,id:string,hash:string){return 'tracefold:suite-draft:'+repo+':'+id+':'+hash}
const LIMIT=600000
/** Unsaved per-file edits for one exact draft identity. */
export function readDraft(key:string,files:number):string[]|undefined{
  try{
    const value=sessionStorage.getItem(key)
    if(value===null||value.length>LIMIT)return undefined
    const parsed=JSON.parse(value)
    return Array.isArray(parsed)&&parsed.length===files&&parsed.every(v=>typeof v==='string')?parsed:undefined
  }catch{return undefined}
}
export function keepDraft(key:string,codes:string[]){try{const value=JSON.stringify(codes);if(value.length>LIMIT)return false;sessionStorage.setItem(key,value);return true}catch{return false}}
export function clearDraft(key:string){try{sessionStorage.removeItem(key)}catch{/* Browser storage can be unavailable. */}}
