(* Foreign effects for the Soma controller. No market, scheduling or worker
   decisions live here. Each call performs one named adapter operation. *)
open Util
open Lwt.Infix
let root () =
  let p=Option.value ~default:(Sys.getcwd()/".agora") (Sys.getenv_opt "AGORA_HOME") in
  mkdir p;canonical p
let source () = canonical(Option.value ~default:(Sys.getcwd()) (Sys.getenv_opt "AGORA_SOURCE"))
(* Opt in once per registry. Child agents, browsers and CI inherit the
   same selector even when launched by the background service. *)
let () = match Sys.getenv_opt "AGORA_SOURCE" with
  | Some src ->
    let registry=Option.value ~default:(Sys.getcwd()/".agora") (Sys.getenv_opt "AGORA_HOME") in
    if Sys.file_exists(registry/"compute.json") then begin
      Unix.putenv "AGORA_HOME" (canonical registry);
      Unix.putenv "AGORA_COMPUTE_HVT" (canonical(src/"scripts/compute-hvt"))
    end
  | None -> ()
let lock root f =
  mkdir root;
  let fd=Unix.openfile (root/"controller.lock") [Unix.O_CREAT;Unix.O_RDWR] 0o600 in
  Unix.lockf fd Unix.F_LOCK 0;
  Lwt.finalize f (fun ()->Unix.lockf fd Unix.F_ULOCK 0;Unix.close fd;Lwt.return_unit)
let perform args =
  let root=root() in
  match args with
  | ["lifecycle-lock";m] ->
    (* a market without a runtime was torn down (or never made): nothing to lock *)
    Lwt.return[if not(Sys.file_exists(Resources.runtime root m)) then "missing"
      else if Maintenance.acquire(Maintenance.market_lock root m) then "locked" else "busy"]
  | ["lifecycle-unlock";m] -> Maintenance.release(Maintenance.market_lock root m);Lwt.return []
  | ["maintenance-lock"] -> Lwt.return[if Maintenance.acquire(Maintenance.service_lock root) then "locked" else "busy"]
  | ["maintenance-start"] -> Lwt.return[Maintenance.start root]
  | ["maintenance-ensure"] -> Lwt.return[Maintenance.ensure root]
  | "group"::args ->
    (* agoras joined around one coordinator: scripts/group/cli.py *)
    Unix.execvp "python3" (Array.of_list ("python3"::(source()/"scripts/group/cli.py")::args))
  | ["run-kind";name] ->
    Lwt.return [if Sys.file_exists (Resources.runtime root name/"thread.json") then "thread" else "market"]
  | "thread"::args ->
    Store.get root ["config"] >>= fun config ->
    (match Sys.getenv_opt "KYKEON_DIR", Option.map Wire.decode config with
     | None, Some [_;kykeon] -> Unix.putenv "KYKEON_DIR" kykeon | _ -> ());
    Unix.execvp "python3" (Array.of_list ("python3"::(source()/"scripts/threads/cli.py")::args))
  | ["compute-hosts"] -> Process.checked ~cwd:root (source()/"scripts/compute-hvt") ["--hosts"] >|= fun s->[String.trim s]
  | ["catalog-list"] -> Catalog.snapshot root "list" >|= fun snapshot ->
    List.map (fun run ->
      let kind = if Yojson.Safe.Util.member "kind" run = str "thread" then "thread" else "market" in
      String.concat "  " [kind;string(field "id" run);String.concat ", " (strings(field "state" run))])
      (Yojson.Safe.Util.to_list(field "runs" snapshot))
  | ["catalog";disposition] -> Catalog.snapshot root disposition >|= fun j->[json_text j]
  | ["database-schema";name] -> Catalog.database_metadata root ["schema";name] >|= fun s->[String.trim s]
  | ["catalog-dashboard"] -> Catalog.dashboard root >|= fun text->[text]
  | ["logs-read";m;"";"builds";cursor] -> Lwt.return(Observation.read_builds root m cursor)
  | ["logs-read";m;p;cursor] -> Lwt.return(Observation.read_logs root m p cursor)
  | ["logs-read";m;p;stream;cursor] -> Lwt.return(Observation.read_logs ~stream root m p cursor)
  | ["confirmed-finish";m;scope] -> Lwt.return [if Market.confirmed_finish ~all:(scope="all") root m then "yes" else "no"]
  | ["finish-runtime";m] -> Maintenance.finish root m >|= fun ()->[]
  | ["final-plan";m] -> Market.render_plan ~force:true root m >|= fun ()->[]
  | ["plan-refresh";m] -> Market.render_plan root m >|= fun ()->[]
  | ["maintenance-stop"] -> Maintenance.stop root;Lwt.return []
  | ["maintenance-status"] -> Lwt.return(Maintenance.status root)
  | ["maintenance-heartbeat"] ->
    Maintenance.heartbeat root;
    if Sys.file_exists (root/"delegation.sqlite") || List.exists (fun run -> field "state" run = `List [str "running"]) (Catalog.threads root)
    then Process.checked ~cwd:root "python3" [source()/"scripts/threads/cli.py";"_maintain"] >|= fun _ -> []
    else Lwt.return []
  | ["maintenance-roles";m] -> Lwt.return(Maintenance.roles root m)
  | ["maintenance-facts";m;role] -> Lwt.return(Maintenance.facts root m role)
  | ["maintenance-reserve";m;role;count;due] -> Maintenance.reserve root m role count due;Lwt.return []
  | ["maintenance-restart";m;role] -> Lwt.return[Maintenance.restart root m role]
  | ["worker-halt";m;p;reason] -> Maintenance.halt root m p reason;Lwt.return []
  | ["continuation";m;p;rid] -> Lwt.return(Continuation.pending root m p rid)
  | ["worker-transient";m;p;rid;log;reason] -> Continuation.record root m p rid log reason >|= fun ()->[]
  | ["worker-lease";m;p] -> id p;
    if not(Maintenance.acquire(Resources.runtime root m/"participants"/p/"worker.lock")) then fail "participant already has a model worker";
    Lwt.return []
  | ["defaults"] -> Lwt.return [canonical(source()/"../market");canonical(source()/"../kykeon")]
  | "get"::key -> Store.get root key >|= (function None->[]|Some v->Wire.decode v)
  | ["worker-renew";market;participant] ->
    id market; id participant;
    let exe = Resources.controller() in Unix.execv exe [|exe;"worker";market;participant|]
  | ["turn-record";market;participant;rid] ->
    Store.set root ["turns";market;participant] (Wire.encode [rid]) >|= fun ()->[]
  | "put"::key::values -> Store.set root ["markets";key] (Wire.encode values) >|= fun ()->[]
  | ["config-set";p;k] ->
    let p=canonical p and k=canonical k in
    Store.set root ["config"] (Wire.encode[p;k]) >|= fun ()->[]
  | ["markets"] -> Store.list root ["markets"]
  | "prepare"::market::p::k::repo::goal::ci::finish::mode::target::members ->
    lock root (fun ()->Market.prepare root market p k repo goal ci finish mode target members)
  | ["finishes";m] -> Lwt.return[Market.finishes root m]
  | ["nodes-start";m] -> Market.start root m >|= fun s->[s]
  | ["nodes-stop";m] ->
    if not(Sys.file_exists(Resources.runtime root m/"launch.json")) then Lwt.return["no nodes: the market has no launch configuration"] else
    Durable.stop_all root m >>= fun ()->Market.stop root m >|= fun s->[s]
  | ["teardown";m] -> Teardown.run root m
  | ["mode";m] -> Lwt.return[if Durable.enabled(Resources.config root m) then "durable" else "disposable"]
  | ["durable";m;p] -> Durable.run root m p
  | ["attach";m;p] -> Durable.attach root m p
  | ["observe";m] -> Market.observe root m
  | ["members";m] ->
    let c=Resources.config root m in
    Lwt.return(Yojson.Safe.Util.to_list(field "participants" c) |> List.concat_map(fun j->[string(field "name" j);string(field "provider" j)]))
  | ["service-start";m] ->
    let c=Resources.config root m in
    Lwt.return[Resources.spawn root m "workspace" (Resources.host())
      ["workspace-service";root;m;"0.0.0.0:"^string_of_int(int(field "rpc_port" c))]]
  | ["service-ready";m] ->
    let c=Resources.config root m in
    let sock=Lwt_unix.socket Unix.PF_INET Unix.SOCK_STREAM 0 in
    Lwt.finalize(fun ()->Lwt_unix.connect sock (Unix.ADDR_INET(Unix.inet_addr_loopback,int(field "rpc_port" c))) >|= fun ()->[])
      (fun ()->Lwt_unix.close sock)
  | ["worker-start";m;p] -> id p;
    Lwt.return[Resources.spawn root m ("worker-"^p) (Resources.controller()) ["worker";m;p]]
  | ["processes";m] -> Lwt.return(Resources.processes root m)
  | ["process-status";m] ->
    Lwt.return(List.map(fun role ->
      let j=json(read(Resources.process_path root m role)) in
      role^" "^(if Resources.owner_alive j then "running" else "stopped")^" "^string(field "log" j))
      (Resources.processes root m))
  | ["process-stop";m;role] -> Resources.stop root m role;Lwt.return []
  | ["wait";m;p] -> Market.wait root m p
  | ["request-prepare";m;p;rid] -> Market.request_workspace root m p rid >|= fun ()->[]
  | ["request-submit";m;p;rid;kind] -> Market.submit root m p rid kind >|= fun ()->[]
  | ["request-skip";m;p;rid;why] -> Market.http root m p "POST" ("/v1/skip/"^rid)
      (json_text(`Assoc["why",str why])) >|= fun _->[]
  | "guest"::m::p::args -> Kykeon.turn root m p args
  | ["history";m;p] -> Store.history root m p >|= List.map(fun(h,msg)->h^" "^msg)
  | ["files";m;p] -> Store.workspace_get root m p >|= fun(_,es)->List.map(fun e->e.Snapshot.path) es
  | ["read";m;p;path] -> Store.workspace_get root m p >|= fun(_,es)->
    (match List.find_opt(fun e->e.Snapshot.path=path) es with
    | Some {data=Some s;_}->[s]|_->fail "workspace file not found")
  | ["shell";m;p;command] ->
    if Resources.alive root m ("worker-"^p) then fail "stop the model worker before editing its workspace";
    Kykeon.lease root m p (fun ()->
    Store.workspace_get root m p >>= fun (_,entries) ->
    let work=Workspaces.worktree root m p in Workspaces.replace_worktree work entries;
    Osh.eval (Osh.session work) command >>= fun result ->
    Store.workspace_set root m p ~message:"OSH interactive command" (Workspaces.read_snapshot work)
    >|= fun _->[string_of_int result.code;result.stdout;result.stderr])
  | ["sleep"] -> Lwt_unix.sleep 1. >|= fun ()->[]
  | _ -> fail "unknown adapter operation"
let call args =
  try "ok"::Lwt_main.run(perform args) with
  | Error why -> ["error";why]
  | e -> ["error";Printexc.to_string e]
