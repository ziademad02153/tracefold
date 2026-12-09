import type { ComponentType } from 'react'

export type Source = {repository:string;revision:string;content_hash:string;file_count:number}
export type ExecutionActivity = {repo:string;profile_count:number;run_count:number;suite_count?:number;latest_run:{id:string;profile_id:string;status:string;completed_at:string;summary?:Record<string,number>}|null}
export type NativeTest = {id:string;status:string;detail:string;seconds?:number;origin?:string}
export type ExecutionRun = {id:string;status:string;started_at:string;completed_at:string;environment_id:string;profile_hash:string;
  suite_id?:string;suite_hash?:string;baseline_empty?:boolean;comparison?:{same_suite:boolean;same_environment:boolean;source_changed:boolean;complete:boolean;changes:{id:string;before:string;after:string}[];added:string[];removed:string[];existing_inventory?:{added:string[];removed:string[]}};
  summary?:Record<string,number>;tests:NativeTest[];collected:string[];log?:string;error?:string;
  coverage?:{percent_covered:number;percent_covered_display:string;covered_lines:number;num_statements:number;missing_lines:number;files?:Record<string,{covered_lines:number;num_statements:number;percent_covered:number}>};
  environment_snapshot?:{target?:string};triage?:{items:{test:string;path?:string;verdict:'code_bug'|'wrong_expectation'|'unclear';confidence:'high'|'medium'|'low';explanation:string}[]};findings?:{undefined_behaviour?:{test:string;message:string}[];static_analysis?:{path:string;line:number;severity:string;id:string;message:string}[]};effective_config?:unknown;collection_errors?:unknown[];collection_skips?:unknown[];artifacts?:{name:string;media_type:string;sha256:string;content:string}[]}
export type ExecutionProfile = {id:string;repo:string;state:string;provider_id:string;provider_version:string;source:Source;requested_ref?:string;
  profile_hash:string;config:Record<string,unknown>;error?:string;created_at:string;
  environment?:{id:string;target?:string;manifest?:unknown;log?:string};runs:ExecutionRun[]}
export type Discovery = {source:Source;provider_id:string;provider_version:string;discovery:Record<string,unknown>}
export type EditorProps = {value:Record<string,unknown>;onChange:(value:Record<string,unknown>)=>void;disabled:boolean;discovery:Record<string,unknown>}
export type GenerationCatalog = {targets:{id:string;label:string;description:string}[];max_selection:number;options:Record<string,unknown>;environment_ready:boolean;limits:string[]}
export type GenerationOptionsProps = {catalog:GenerationCatalog;value:Record<string,unknown>;onChange:(value:Record<string,unknown>)=>void;disabled:boolean}
export type RepositorySuite = {id:string;repo:string;origin_profile_id:string;origin_source:Source;provider_id:string;suite_hash:string;state:string;created_at:string;files:{path:string;content:string;sha256?:string}[];metadata:Record<string,unknown>}
export type ProviderView = {label:string;defaults:(discovery:Record<string,unknown>)=>Record<string,unknown>;Editor:ComponentType<EditorProps>;supportsGeneration?:boolean;GenerationOptions?:ComponentType<GenerationOptionsProps>}
