open Util
let runtime root market = id market;root/"runtime"/market
let config root market = json(read(runtime root market/"launch.json"))
let host () = match Sys.getenv_opt "AGORA_HOST" with Some p->canonical p|None->fail "AGORA_HOST is unset; use ./agora"
let controller () = match Sys.getenv_opt "AGORA_CONTROLLER" with Some p->canonical p|None->fail "AGORA_CONTROLLER is unset; use ./agora"
let owner_alive j =
  let pid=int(field "pid" j) and owner=string(field "owner" j) in
  try Unix.kill pid 0;
    let ch=Unix.open_process_args_in "/bin/ps" [|"ps";"-p";string_of_int pid;"-o";"args="|] in
    let line=try input_line ch with End_of_file->"" in ignore(Unix.close_process_in ch);
    let needle="supervise "^owner^" " in
    let rec contains i= i+String.length needle<=String.length line &&
      (String.sub line i (String.length needle)=needle || contains(i+1)) in contains 0
  with _ -> false
let process_path root market role = id role;runtime root market/"processes"/(role^".json")
let alive root market role = let p=process_path root market role in Sys.file_exists p && owner_alive(json(read p))
let spawn root market role program args =
  if alive root market role then fail "process already running: %s" role;
  let p=process_path root market role in mkdir(Filename.dirname p);
  let log=runtime root market/"logs"/(role^".log") in mkdir(Filename.dirname log);
  let owner=random_token() in
  let out=Unix.openfile log [Unix.O_WRONLY;Unix.O_APPEND;Unix.O_CREAT] 0o600
  and input=Unix.openfile "/dev/null" [Unix.O_RDONLY] 0 in
  let executable=host() in
  let argv=Array.of_list(executable::"supervise"::owner::program::args) in
  let pid=Fun.protect ~finally:(fun ()->Unix.close out;Unix.close input)
    (fun ()->Unix.create_process executable argv input out out) in
  write p (json_text(`Assoc["pid",`Int pid;"owner",str owner;"role",str role;"log",str log]));
  string_of_int pid
let stop root market role =
  let p=process_path root market role in
  if Sys.file_exists p then begin
    let j=json(read p) in
    if owner_alive j then begin
      let pid=int(field "pid" j) in
      (try Unix.kill (-pid) Sys.sigterm with _->());
      let rec wait n =
        (try ignore(Unix.waitpid [Unix.WNOHANG] pid) with _->());
        if owner_alive j && n>0 then (Unix.sleepf 0.1;wait(n-1)) in wait 50;
      if owner_alive j then (try Unix.kill (-pid) Sys.sigkill with _->())
    end;
    Sys.remove p
  end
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
