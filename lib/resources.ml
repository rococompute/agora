open Util
let runtime root market = id market;root/"runtime"/market
let placement root market participant =
  let path=runtime root market/"participants"/participant/"placement.json" in
  if lease_held path <> Some true then None else
  try match json(read path) with `Assoc _ as record->Some record | _->None
  with Sys_error _ | Error _ -> None
(* Retained registries can predate the checkout rename. A configured custom
   engine always wins when its directory is still present. *)
let engine_path path =
  if Filename.basename path = "pantheon" && not (Sys.file_exists path) then
    let moved = Filename.dirname path/"market" in
    if Sys.file_exists (moved/"main.exe") then moved else path
  else path
let config root market =
  match json(read(runtime root market/"launch.json")) with
  | `Assoc fields when not (List.mem_assoc "engine" fields) ->
    (match List.assoc_opt "pantheon" fields with
     | Some (`String old) ->
       let engine = engine_path old in
       let fields = List.map (function
         | "node", `String node when node = old/"main.exe" -> "node", `String (engine/"main.exe")
         | field -> field) fields in
       `Assoc (("engine",`String engine)::fields)
     | _ -> `Assoc fields)
  | value -> value
let host () = match Sys.getenv_opt "AGORA_HOST" with Some p->canonical p|None->fail "AGORA_HOST is unset; use ./agora"
let controller () = match Sys.getenv_opt "AGORA_CONTROLLER" with Some p->canonical p|None->fail "AGORA_CONTROLLER is unset; use ./agora"
let placement_env config =
  let target=match Yojson.Safe.Util.member "targetHost" config with `String s->s | _->"auto" in
  ["AGORA_TARGET_HOST",target]
let owner_alive j =
  let pid=int(field "pid" j) and owner=string(field "owner" j) in
  try if pid<=1 then raise Exit;Unix.kill pid 0;
    let ch=Unix.open_process_args_in "/bin/ps" [|"ps";"-p";string_of_int pid;"-o";"stat=,args="|] in
    let line=try input_line ch |> String.trim with End_of_file->"" in ignore(Unix.close_process_in ch);
    if line="" || line.[0]='Z' then raise Exit;
    let needle="supervise "^owner^" " in
    let rec contains i= i+String.length needle<=String.length line &&
      (String.sub line i (String.length needle)=needle || contains(i+1)) in contains 0
  with _ -> false
let child_alive j =
  try
    let pid=int(field "pid" j) and child=int(field "child" j) in
    if pid<=1 || child<=1 then raise Exit;
    let ch=Unix.open_process_args_in "/bin/ps"
      [|"ps";"-p";string_of_int child;"-o";"stat=,pgid=,args="|] in
    let line=try input_line ch |> String.trim with End_of_file->"" in
    ignore(Unix.close_process_in ch);
    if line="" || line.[0]='Z' then raise Exit;
    let stat=String.index line ' ' in
    let line=String.trim(String.sub line stat (String.length line-stat)) in
    let split=String.index line ' ' in
    int_of_string(String.sub line 0 split)=pid &&
    String.trim(String.sub line split (String.length line-split))=
      String.concat " " (string(field "program" j)::strings(field "args" j))
  with _->false
let owned j = owner_alive j || child_alive j
let pending path owner program args metadata =
  write path (json_text(`Assoc(["pid",`Int 0;"owner",str owner;"program",str program;
    "args",`List(List.map str args);"state",str "starting";"at",`Float(now())]@metadata)))
let update path owner values =
  if Sys.file_exists path then
    let j=json(read path) in
    if string(field "owner" j)=owner then
      write path (json_text(`Assoc(values @ (Yojson.Safe.Util.to_assoc j |>
        List.filter(fun(k,_)->not(List.mem_assoc k values))))))
let condition path =
  if not(Sys.file_exists path) then "missing" else
  let j=json(read path) in
  if owner_alive j then "running" else if child_alive j then "orphan" else
  match List.assoc_opt "state" (Yojson.Safe.Util.to_assoc j) with
  | Some (`String "starting") when now() -. Yojson.Safe.Util.to_float(field "at" j)<5. -> "running"
  | Some (`String "exited") when int(field "code" j)=0 -> "clean"
  | _ -> "crashed"
let process_path root market role = id role;runtime root market/"processes"/(role^".json")
let alive root market role = let c=condition(process_path root market role) in c="running" || c="orphan"
let spawn_at p log role program args =
  if Sys.file_exists p && (let c=condition p in c="running" || c="orphan") then fail "process already running: %s" role;
  mkdir(Filename.dirname p);mkdir(Filename.dirname log);
  let owner=random_token() in
  pending p owner program args ["role",str role;"log",str log];
  let out=Unix.openfile log [Unix.O_WRONLY;Unix.O_APPEND;Unix.O_CREAT] 0o600
  and input=Unix.openfile "/dev/null" [Unix.O_RDONLY] 0 in
  let executable=host() in
  let argv=Array.of_list(executable::"supervise"::owner::"--receipt"::p::program::args) in
  let pid=Fun.protect ~finally:(fun ()->Unix.close out;Unix.close input)
    (fun ()->Unix.create_process executable argv input out out) in
  let rec registered fuel =
    let j=json(read p) in
    if int(field "pid" j)=pid then () else if fuel>0 then
      (Unix.sleepf 0.01;registered(fuel-1)) else begin
      (try Unix.kill (-pid) Sys.sigkill with _->());
      (try Unix.kill pid Sys.sigkill with _->());
      fail "supervisor did not register: %s" role
    end in
  registered 500;
  string_of_int pid
let spawn root market role program args =
  spawn_at (process_path root market role) (runtime root market/"logs"/(role^".log")) role program args
let stop_at p =
  if Sys.file_exists p then begin
    (* A concurrent stop can arrive between spawn and the helper's first
       receipt write. Give that owned generation time to publish its PID. *)
    let rec registering fuel =
      if Sys.file_exists p then let j=json(read p) in
      if int(field "pid" j)=0 && fuel>0 then (Unix.sleepf 0.01;registering(fuel-1)) in
    registering 500;
    let j=json(read p) in
    if owned j then begin
      let pid=int(field "pid" j) in
      (try Unix.kill (-pid) Sys.sigterm with _->());
      let rec wait n =
        (try ignore(Unix.waitpid [Unix.WNOHANG] pid) with _->());
        if owned j && n>0 then (Unix.sleepf 0.1;wait(n-1)) in wait 50;
      if owned j then (try Unix.kill (-pid) Sys.sigkill with _->())
    end;
    Sys.remove p
  end
let stop root market role = stop_at(process_path root market role)
let processes root market =
  let p=runtime root market/"processes" in
  if not(Sys.file_exists p) then [] else
  Sys.readdir p |> Array.to_list |> List.filter_map(fun name->
    if Filename.check_suffix name ".json" then Some(Filename.chop_suffix name ".json") else None) |> List.sort String.compare
let ports root n =
  let dir=root/"runtime" in
  let reserved=if not(Sys.file_exists dir) then [] else Sys.readdir dir |> Array.to_list |>
    List.concat_map(fun name -> let p=dir/name/"ports.json" in
      if not(Sys.file_exists p) then [] else
      match List.assoc_opt "extra" (Yojson.Safe.Util.to_assoc(json(read p))) with
      | Some (`List xs)->List.map int xs|_->[]) in
  let rec allocate fuel =
    if fuel=0 then fail "could not allocate unreserved workspace ports";
    let sockets=List.init n(fun _->Unix.socket Unix.PF_INET Unix.SOCK_STREAM 0) in
    let chosen=Fun.protect ~finally:(fun ()->List.iter Unix.close sockets) (fun ()->
      List.map(fun s->Unix.bind s (Unix.ADDR_INET(Unix.inet_addr_any,0));
        match Unix.getsockname s with Unix.ADDR_INET(_,p)->p|_->assert false) sockets) in
    if List.exists(fun p->List.mem p reserved) chosen then allocate(fuel-1) else chosen in
  allocate 100
let base_port root n =
  let dir=root/"runtime" in
  let reserved=if not(Sys.file_exists dir) then [] else
    Sys.readdir dir |> Array.to_list |> List.filter_map(fun name ->
      let p=dir/name/"ports.json" in if Sys.file_exists p then Some(json(read p)) else None) in
  let used p = List.exists(fun j -> let base=int(field "base" j) and count=int(field "count" j) in
    p<base+count && base<p+n) reserved in
  let rec try_base p =
    if p+n>45000 then fail "no free node port range";
    if used p then try_base(p+n) else
    let sockets=ref[] in
    try for i=0 to n-1 do let s=Unix.socket Unix.PF_INET Unix.SOCK_STREAM 0 in
      sockets:=s::!sockets;Unix.bind s (Unix.ADDR_INET(Unix.inet_addr_loopback,p+i)) done;
      List.iter Unix.close !sockets;p
    with Unix.Unix_error(Unix.EADDRINUSE,_,_) -> List.iter Unix.close !sockets;try_base(p+n)
  in try_base 30000
