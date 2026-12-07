(* Host facts and operations. Restart eligibility, timing and retry limits
   are defined in core/maintenance.soma, not in this adapter. *)
open Util
let locks : (string,Unix.file_descr) Hashtbl.t = Hashtbl.create 8
let acquire path =
  mkdir(Filename.dirname path);
  if Hashtbl.mem locks path then false else
  let fd=Unix.openfile path [Unix.O_CREAT;Unix.O_RDWR;Unix.O_CLOEXEC] 0o600 in
  try Unix.lockf fd Unix.F_TLOCK 0;Hashtbl.add locks path fd;true
  with Unix.Unix_error((Unix.EACCES|Unix.EAGAIN),_,_)->Unix.close fd;false
let release path =
  match Hashtbl.find_opt locks path with None->()|Some fd->Hashtbl.remove locks path;Unix.close fd
let market_lock root m = Resources.runtime root m/"lifecycle.lock"
let service_lock root = root/"service.lock"
let receipt root = root/"service.json"
let start root =
  let lock=root/"service-launch.lock" in
  if not(acquire lock) then fail "service startup is already in progress";
  Fun.protect ~finally:(fun ()->release lock) (fun ()->
    if not(acquire(service_lock root)) then fail "maintenance service is already running";
    release(service_lock root);
    Resources.spawn_at (receipt root) (root/"service.log") "maintenance"
      (Resources.controller()) ["service";"run"])
let heartbeat root = write(root/"service-heartbeat.json")
  (json_text(`Assoc["pid",`Int(Unix.getpid());"at",`Float(now())]))
let running root =
  let free=acquire(service_lock root) in
  if free then release(service_lock root);
  not free
let ensure root =
  let lock=root/"service-launch.lock" in
  let rec enter fuel =
    if acquire lock then () else if fuel>0 then (Unix.sleepf 0.05;enter(fuel-1))
    else fail "maintenance startup is busy" in
  enter 200;
  Fun.protect ~finally:(fun ()->release lock) (fun ()->
    if running root then "existing" else begin
      ignore(Resources.spawn_at (receipt root) (root/"service.log") "maintenance"
        (Resources.controller()) ["service";"run"]);
      let rec ready fuel =
        if running root then "created" else if fuel>0 then (Unix.sleepf 0.05;ready(fuel-1))
        else fail "maintenance did not become ready; inspect service.log" in
      ready 200
    end)
let status root =
  let available=acquire(service_lock root) in
  if available then release(service_lock root);
  ["maintenance: "^(if available then "stopped" else "running");"log: "^root/"service.log"]
let stop root =
  if Sys.file_exists(receipt root) && Resources.owned(json(read(receipt root))) then Resources.stop_at(receipt root)
  else if not(acquire(service_lock root)) then fail "service is running in the foreground; stop it with Ctrl-C"
  else release(service_lock root)
let roles root market =
  ["workspace";"inbox"] @
  (Resources.config root market |> field "participants" |> Yojson.Safe.Util.to_list |>
    List.map(fun j->"node-"^string(field "name" j))) @
  (Resources.processes root market |> List.filter(String.starts_with ~prefix:"worker-"))
let legacy_alive root market role =
  let dir=Pantheon.net root market/".standalone" in
  let path=dir/"pids"/(if role="inbox" then "inbox.pid" else
    String.sub role 5 (String.length role-5)^".node.pid") in
  try
    let pid=int_of_string(String.trim(read path)) in if pid<=1 then raise Exit;
    let ch=Unix.open_process_args_in "/bin/ps" [|"ps";"-p";string_of_int pid;"-o";"args="|] in
    let line=try input_line ch with End_of_file->"" in ignore(Unix.close_process_in ch);
    let expected=if role="inbox" then
      string(field "pantheon" (Resources.config root market))/"scripts/inbox-http.py"^" serve "^dir/"inbox.json"
      else string(field "node" (Resources.config root market))^" node "^Pantheon.net root market/
        String.sub role 5 (String.length role-5) in
    (* Python may report its absolute executable path. Match its exact script
       and private config suffix, never a PID alone. *)
    let n=String.length expected in
    let rec contains i=i+n<=String.length line && (String.sub line i n=expected || contains(i+1)) in
    contains 0
  with _->false
(* The standalone down script trusts its PID files. A retained finished
   market can be months old, so only signal a verified process identity. *)
let finish root market =
  let open Lwt.Infix in
  let config = Resources.config root market in
  let participants = Yojson.Safe.Util.to_list (field "participants" config) in
  (if not (Durable.enabled config) then Lwt.return_unit else
     Lwt_list.iter_s (fun member ->
       let name = string (field "name" member) in
       let run = Resources.runtime root market/"participants"/name/"durable" in
       Durable.finish run (string (field "provider" member)) market name) participants)
  >>= fun () ->
  let workers, others = Resources.processes root market |> List.partition (String.starts_with ~prefix:"worker-") in
  List.iter (Resources.stop root market) (workers @ others);
  let pids = Pantheon.net root market/".standalone/pids" in
  let stop_legacy role file =
    if legacy_alive root market role then begin
      let pid = int_of_string (String.trim (read (pids/file))) in
      (try Unix.kill pid Sys.sigterm with Unix.Unix_error (Unix.ESRCH,_,_) -> ());
      let rec wait n =
        if legacy_alive root market role then
          if n = 0 then fail "still stopping %s" role else (Unix.sleepf 0.05; wait (n-1)) in
      wait 100
    end;
    if Sys.file_exists (pids/file) then Sys.remove (pids/file) in
  List.iter (fun member ->
    let name = string (field "name" member) in stop_legacy ("node-"^name) (name^".node.pid")) participants;
  stop_legacy "inbox" "inbox.pid";
  Lwt.return_unit

let facts root market role =
  let p=Resources.process_path root market role in
  let state=if Sys.file_exists p then
    let j=json(read p) in
    let c=Resources.condition p in
    if c="running" then c else if List.mem_assoc "halt" (Yojson.Safe.Util.to_assoc j) then "halted"
    else if List.mem_assoc "transient" (Yojson.Safe.Util.to_assoc j) then "transient" else c
  else if role="inbox" then (if legacy_alive root market role then "running" else "crashed")
  else if String.starts_with ~prefix:"node-" role then
    (if legacy_alive root market role then "running" else "unmanaged") else "missing" in
  let retry=Resources.runtime root market/"restarts"/(role^".json") in
  let count,due=if Sys.file_exists retry then let j=json(read retry) in int(field "attempts" j),int(field "due" j) else 0,0 in
  [state;string_of_int count;string_of_int due;string_of_int(int_of_float(now()))]
let reserve root market role count due =
  id role;
  write(Resources.runtime root market/"restarts"/(role^".json"))
    (json_text(`Assoc["attempts",`Int(int_of_string count);"due",`Int(int_of_string due);"at",`Float(now())]))
let halt root market participant reason =
  let path=Resources.process_path root market ("worker-"^participant) in
  Option.iter(fun owner->Resources.update path owner ["halt",str reason]) (Sys.getenv_opt "AGORA_PROCESS_OWNER")
let restart root market role =
  (* This operation is invoked only while holding the lifecycle lock. Stop
     an owned orphan group before starting its replacement. *)
  Resources.stop root market role;
  let c=Resources.config root market in
  if role="workspace" then
    Resources.spawn root market role (Resources.host())
      ["workspace-service";root;market;"0.0.0.0:"^string_of_int(int(field "rpc_port" c))]
  else if role="inbox" then begin
    let pid=Resources.spawn root market role "/usr/bin/python3"
      [string(field "pantheon" c)/"scripts/inbox-http.py";"serve";Pantheon.net root market/".standalone/inbox.json"] in
    write(Pantheon.net root market/".standalone/pids/inbox.pid") pid;pid
  end else if String.starts_with ~prefix:"node-" role then begin
    let name=String.sub role 5 (String.length role-5) in id name;
    let home=Pantheon.net root market/name in
    let pid=Resources.spawn root market role (string(field "node" c))
      (["node";home;"--backend";"cmd:"^Pantheon.net root market/".standalone"/name/"backend.sh"] @ Pantheon.node_args root market) in
    write(Pantheon.net root market/".standalone/pids"/(name^".node.pid")) pid;pid
  end else if String.starts_with ~prefix:"worker-" role then begin
    let name=String.sub role 7 (String.length role-7) in id name;
    Resources.stop root market ("guest-"^name);
    Resources.spawn root market role (Resources.controller()) ["worker";market;name]
  end else fail "unsupported maintenance role: %s" role
