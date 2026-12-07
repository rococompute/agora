(* Read-only desktop/control-plane facts. No tokens, prompts, or model calls. *)
open Util
open Lwt.Infix
let browsers root market participant =
  let dir = Resources.runtime root market/"participants"/participant/"browsers" in
  if not (Sys.file_exists dir) then [] else
  Sys.readdir dir |> Array.to_list |> List.filter_map (fun file ->
    match (if Filename.check_suffix file ".log" then Some (Filename.chop_suffix file ".log") else None) with
    | Some id when String.length id = 32 && String.for_all (function
        | '0'..'9' | 'a'..'f' -> true | _ -> false) id -> Some id
    | _ -> None) |> List.sort String.compare |> List.map str

let snapshot root disposition =
  Store.list root ["markets"] >>= fun ids ->
  Lwt_list.map_s(fun market->
    Store.get root ["markets";market] >|= fun state->
    let state=match state with None->[]|Some s->Wire.decode s in
    let base=["id",str market;"state",`List(List.map str state)] in
    try
      let config=Resources.config root market in
      let participants=Yojson.Safe.Util.to_list(field "participants" config) |> List.map(fun p->
        let name=string(field "name" p) in
        let receipt=Resources.process_path root market ("worker-"^name) in
        `Assoc["name",str name;"provider",field "provider" p;"browsers",`List(browsers root market name);"process",str(Resources.condition receipt)]) in
      `Assoc(base@["participants",`List participants])
    with Error why->`Assoc(base@["participants",`List [];"error",str why])) ids >|= fun runs->
  `Assoc["version",`Int 1;"root",str root;"disposition",str disposition;
    "service",`Assoc["running",`Bool(Maintenance.running root)];"runs",`List runs]
let dashboard root =
  snapshot root "snapshot" >|= fun j->
  let running=field "running" (field "service" j)=`Bool true in
  let lines=Yojson.Safe.Util.to_list(field "runs" j) |> List.map(fun run->
    string(field "id" run)^"  "^String.concat ", " (strings(field "state" run))^"  ("^
    string_of_int(List.length(Yojson.Safe.Util.to_list(field "participants" run)))^" participants)") in
  "\027[H\027[2JAgora\nService: "^(if running then "running" else "stopped")^"\nState: "^root^"\n\n"^
  (if lines=[] then "No retained markets.\n" else String.concat "\n" lines)
