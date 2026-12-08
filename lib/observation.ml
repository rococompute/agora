(* A viewer follows files only; closing it cannot stop a worker or VM. *)
open Util
let latest_console turns =
  if not(Sys.file_exists turns) then [] else
    Sys.readdir turns |> Array.to_list |> List.filter_map(fun dir->
      let path=turns/dir/"console.log" in
      if Sys.file_exists path then Some((Unix.stat path).Unix.st_mtime,path) else None)
    |> List.sort(fun(a,_)(b,_)->Float.compare b a) |> function []->[]|(_,p)::_->[p]

let follow paths cursor =
  let old=if cursor="" then [] else Yojson.Safe.Util.to_assoc(json cursor) in
  let buffer=Buffer.create 1024 in
  let next=List.filter Sys.file_exists paths |> List.map(fun path->
    let stat=Unix.stat path in
    let previous=List.assoc_opt path old in
    let offset=match previous with
      | Some (`List [`Int inode;`Int size]) when inode=stat.Unix.st_ino && size<=stat.Unix.st_size->size
      | _->max 0 (stat.Unix.st_size-32768) in
    let start=max offset (stat.Unix.st_size-65536) in
    if start<stat.Unix.st_size then begin
      Buffer.add_string buffer ("\n--- "^Filename.basename(Filename.dirname path)^"/"^Filename.basename path^" ---\n");
      let ch=open_in_bin path in
      Fun.protect ~finally:(fun ()->close_in ch) (fun ()->
        seek_in ch start;Buffer.add_string buffer (really_input_string ch (stat.Unix.st_size-start)))
    end;
    path,`List[`Int stat.Unix.st_ino;`Int stat.Unix.st_size]) in
  [json_text(`Assoc next);Buffer.contents buffer]

let read_logs ?(stream="all") root market participant cursor =
  id participant;
  if not(List.mem stream ["all";"agent";"node"]) then fail "unknown log stream";
  let config=Resources.config root market in
  let members=Yojson.Safe.Util.to_list(field "participants" config) in
  if not(List.exists(fun p->string(field "name" p)=participant) members) then fail "unknown participant";
  let runtime=Resources.runtime root market in
  let worker=runtime/"logs"/("worker-"^participant^".log") in
  let node=Pantheon.net root market/participant/"node.log" in
  let turns=runtime/"participants"/participant/"turns" in
  let guest=latest_console turns in
  let paths=match stream with "agent"->worker::guest|"node"->[node]|_->worker::node::guest in
  follow paths cursor

let build_paths runtime =
  let dir=runtime/"verification" in
  if not(Sys.file_exists dir) then [] else
  Sys.readdir dir |> Array.to_list |> List.filter_map(fun name ->
    if not((String.starts_with ~prefix:"market-ci." name || String.starts_with ~prefix:"market-build." name) && String.for_all (function
      | 'a'..'z'|'A'..'Z'|'0'..'9'|'.'|'-'|'_' -> true | _ -> false) name) then None else
    let path=dir/name in
    try let st=Unix.lstat path in
      if st.st_kind=Unix.S_REG then Some(st.st_mtime,path) else None
    with Unix.Unix_error(Unix.ENOENT,_,_) -> None)
  |> List.sort compare |> List.map snd

let read_builds root market cursor =
  let paths=build_paths (Resources.runtime root market) |> List.rev
    |> List.filteri(fun index _ -> index < 32) |> List.rev in
  (* Keep program output printable in the observer terminal. *)
  match follow paths cursor with
  | [next;text] -> [next;String.map (function ('\n'|'\t'|' '..'~') as c->c|_->' ') text]
  | result -> result
