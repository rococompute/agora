(* A viewer follows files only; closing it cannot stop a worker or VM. *)
open Util
let latest_console turns =
  if not(Sys.file_exists turns) then [] else
    Sys.readdir turns |> Array.to_list |> List.filter_map(fun dir->
      let path=turns/dir/"console.log" in
      if Sys.file_exists path then Some((Unix.stat path).Unix.st_mtime,path) else None)
    |> List.sort(fun(a,_)(b,_)->Float.compare b a) |> function []->[]|(_,p)::_->[p]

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
  let old=if cursor="" then [] else Yojson.Safe.Util.to_assoc(json cursor) in
  let buffer=Buffer.create 1024 in
  let paths=match stream with "agent"->worker::guest|"node"->[node]|_->worker::node::guest in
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

(* Replay from the first byte so a late viewer sees all cursor movements.
   Each VM starts with a fresh terminal. Viewers never open guest stdin. *)
let watch_terminal root market participant =
  let open Lwt.Infix in
  let runtime = Resources.runtime root market in
  let turns = runtime/"participants"/participant/"turns" in
  let reset () = print_string "\027c"; flush stdout in
  Printf.printf "[agora] Waiting for %s's disposable terminal…\n%!" participant;
  if Unix.isatty Unix.stdin then begin
    (* Terminals answer the TUI's capability queries on stdin. The viewer
       owns no guest input and those answers must not echo over its screen. *)
    let original = Unix.tcgetattr Unix.stdin in
    Unix.tcsetattr Unix.stdin Unix.TCSANOW {original with c_echo=false};
    at_exit (fun () -> try Unix.tcsetattr Unix.stdin Unix.TCSANOW original with _ -> ());
    Sys.catch_break true
  end;
  let final_screen ch =
    let length = in_channel_length ch in
    let start = max 0 (length - 65536) in
    seek_in ch start;
    let lines = really_input_string ch (length-start) |> String.split_on_char '\n' in
    let rec screen acc = function
      | [] -> None
      | line::_ when String.trim line = "----- end of screen -----" ->
        Some (String.concat "\n" (List.rev acc))
      | line::rest -> screen (line::acc) rest in
    let rec find = function
      | [] -> None
      | line::rest when String.trim line = "----- screen (final) -----" -> screen [] rest
      | _::rest -> find rest in
    find lines in
  let rec follow current offset finished =
    if not (Sys.file_exists runtime) then Lwt.return [] else
    match latest_console turns with
    | path::_ when path = current && finished ->
      Lwt_unix.sleep 0.5 >>= fun () -> follow current offset true
    | path::_ ->
      let offset = if path = current then offset else (reset (); 0) in
      let ch = open_in_bin path in
      let receipt = Resources.process_path root market ("guest-"^participant) in
      let bytes,finished = Fun.protect ~finally:(fun () -> close_in ch) (fun () ->
        let snapshot = if Sys.file_exists receipt then None else final_screen ch in
        match snapshot with
        | Some text -> reset (); print_string text; flush stdout; 0,true
        | None ->
          seek_in ch offset;
          let buf = Bytes.create 65536 in
          let n = input ch buf 0 (Bytes.length buf) in
          output stdout buf 0 n; flush stdout; n,false) in
      (if bytes = 65536 then Lwt.pause () else Lwt_unix.sleep 0.2) >>= fun () ->
      follow path (offset + bytes) finished
    | [] -> Lwt_unix.sleep 0.5 >>= fun () -> follow current offset false in
  follow "" 0 false
