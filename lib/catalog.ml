(* Read-only desktop/control-plane facts. No tokens, prompts, or model calls. *)
open Util
open Lwt.Infix
(* Kykeon writes a few lifecycle lines per session, separate from its frame stream. *)
let browser_stopped base =
  let is_stop line =
    let event = match String.index_opt line ' ' with
      | Some i -> String.sub line (i+1) (String.length line-i-1)
      | None -> "" in
    event = "Chromium startup failed" ||
    String.starts_with ~prefix:"Browser launcher stopped (status " event &&
    String.ends_with ~suffix:")" event in
  lease_held (base^".viewer-lease") = Some false ||
  (try List.exists is_stop (String.split_on_char '\n' (read (base^".log")))
   with Sys_error _ -> false) ||
  (* Older Kykeon viewers atomically replace their page on shutdown. *)
  (try String.ends_with ~suffix:"Browser session ended</body>" (read (base^".html"))
   with Sys_error _ -> false)

let browsers root market participant =
  let dir = Resources.runtime root market/"participants"/participant/"browsers" in
  if not (Sys.file_exists dir) then [],[] else
  let ids =
  Sys.readdir dir |> Array.to_list |> List.filter_map (fun file ->
    match (if Filename.check_suffix file ".log" then Some (Filename.chop_suffix file ".log") else None) with
    | Some id when String.length id = 32 && String.for_all (function
        | '0'..'9' | 'a'..'f' -> true | _ -> false) id -> Some id
    | _ -> None) |> List.sort String.compare in
  List.map str ids, List.filter_map (fun id ->
    if browser_stopped (dir/id) then Some(str id) else None) ids

let browser_access root market participant all stopped =
  let dir = Resources.runtime root market/"participants"/participant/"browsers" in
  List.filter_map (fun browser ->
    if List.mem browser stopped then None else
    let id = string browser in
    try Some (id, json (read (dir/(id^".access.json"))))
    with Sys_error _ | Yojson.Json_error _ -> None) all

let browser_fields root run name =
  let all,stopped = browsers root run name in
  ["browsers", `List all; "browserAccess", `Assoc (browser_access root run name all stopped);
   "stoppedBrowsers", `List stopped]

let remote_host root run participant =
  match Resources.placement root run participant with
  | Some placement -> Yojson.Safe.Util.member "remoteHost" placement
  | None -> `Null

(* A thread's CI: "waiting" for a shared slot or "running", while its
   supervisor holds the lock on ci.lease (scripts/threads/state.py). *)
let thread_ci dir =
  let path = dir/"ci.lease" in
  if lease_held path <> Some true then `Null else
  match String.trim (read path) with
  | "waiting" | "running" as phase -> str phase
  | _ -> `Null
  | exception Sys_error _ -> `Null

let threads root =
  let dir = root/"runtime" in
  if not (Sys.file_exists dir) then [] else
  Sys.readdir dir |> Array.to_list |> List.sort String.compare |> List.filter_map (fun id ->
    if not (valid_id id) then None else
    try
      let cfg = json (read (dir/id/"thread.json")) in
      let agent = field "agent" cfg in
      let pending = List.exists (fun item -> field "state" item = str "pending")
        (Yojson.Safe.Util.to_list (field "landings" cfg)) in
      let reserved = match Yojson.Safe.Util.member "orchestrator" cfg with
        | `Bool true -> (match Yojson.Safe.Util.member "orchestratorHost" cfg with
            | `String _ as host -> host | _ -> str "local")
        | _ -> `Null in
      let actual = match Resources.placement root id (string agent) with
        | Some p when Yojson.Safe.Util.member "local" p = `Bool true -> str "local"
        | Some p -> Yojson.Safe.Util.member "remoteHost" p
        | None -> `Null in
      Some (`Assoc ["orchestratorHost",reserved;"placementHost",actual;"targetHost",Yojson.Safe.Util.member "targetHost" cfg;"hasPendingLandings",`Bool pending;"ci",thread_ci (dir/id);"id",str id;"kind",str "thread";"state",`List [field "state" cfg];
        "participants",`List [`Assoc (["name",agent;"provider",str(canonical_agent (string agent));"remoteHost",remote_host root id (string agent)] @ browser_fields root id (string agent))]])
    with Sys_error _ -> None)

let database_metadata root args =
  let source = Filename.dirname(Resources.controller()) in
  Process.checked ~timeout:25. ~cwd:root "python3"
    ([source/"scripts/threads/databases.py"; "--operator"; root] @ args)

let snapshot root disposition =
  Store.list root ["markets"] >>= fun ids ->
  Lwt_list.map_s(fun market->
    Store.get root ["markets";market] >|= fun state->
    let state=match state with None->[]|Some s->Wire.decode s in
    let base=["id",str market;"state",`List(List.map str state)] in
    try
      let config=Resources.config root market in
      let ci=match Yojson.Safe.Util.member "ci" config with `String command->command<>""|_->false in
      let participants=Yojson.Safe.Util.to_list(field "participants" config) |> List.map(fun p->
        let name=string(field "name" p) in
        let receipt=Resources.process_path root market ("worker-"^name) in
        `Assoc (["remoteHost",remote_host root market name;"name",str name;"provider",str(canonical_agent (string(field "provider" p)));"process",str(Resources.condition receipt)] @ browser_fields root market name)) in
      let builds=Observation.build_paths (Resources.runtime root market) in
      `Assoc(base@["targetHost",Yojson.Safe.Util.member "targetHost" config;"participants",`List participants;"hasBuilds",`Bool(ci || builds<>[]);
        "building",`Bool(List.exists (fun path -> lease_held path = Some true) builds)])
    with Error why->`Assoc(base@["participants",`List [];"error",str why])) ids >>= fun runs->
  (if Sys.file_exists(root/"databases") then database_metadata root ["list"] >|= json
   else Lwt.return (`List [])) >|= fun databases ->
  `Assoc["version",`Int 1;"root",str root;"databases",databases;"disposition",str disposition;
    "service",`Assoc["running",`Bool(Maintenance.running root)];"runs",`List (runs @ threads root)]
let dashboard root =
  snapshot root "snapshot" >|= fun j->
  let running=field "running" (field "service" j)=`Bool true in
  let lines=Yojson.Safe.Util.to_list(field "runs" j) |> List.map(fun run->
    string(field "id" run)^"  "^String.concat ", " (strings(field "state" run))^"  ("^
    string_of_int(List.length(Yojson.Safe.Util.to_list(field "participants" run)))^" participants)") in
  "\027[H\027[2JAgora\nService: "^(if running then "running" else "stopped")^"\nState: "^root^"\n\n"^
  (if lines=[] then "No retained markets.\n" else String.concat "\n" lines)
