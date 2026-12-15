open Util
open Lwt.Infix
type participant = { name:string; token_hash:string; lock:Lwt_mutex.t }
let runtime root market = root/"runtime"/market
let worktree root market participant = runtime root market/"participants"/participant/"worktree"
let replace_worktree root entries =
  mkdir root;
  let stage=Filename.temp_file ~temp_dir:(Filename.dirname root) "workspace-" ".stage" in
  Sys.remove stage; Unix.mkdir stage 0o700;
  Fun.protect ~finally:(fun () -> if Sys.file_exists stage then rm_tree stage) (fun () ->
    Snapshot.materialize stage entries;
    Array.iter(fun name -> if name<>".git" && name<>".agora-tmp" then rm_tree (root/name)) (Sys.readdir root);
    Array.iter(fun name -> Unix.rename (stage/name) (root/name)) (Sys.readdir stage))
let read_snapshot root = Snapshot.read_directory ~exclude:[".git";".agora-tmp"] root
let reset root market participant entries message =
  replace_worktree (worktree root market participant) entries;
  Store.workspace_set root market participant ~message entries
let serve root market listen =
  id market;
  let capabilities = read (runtime root market/"capabilities.json") in
  let generation = sha capabilities in
  let participants = json capabilities |> Yojson.Safe.Util.to_list |>
    List.map(fun j -> {name=string(field "name" j);token_hash=string(field "sha256" j);lock=Lwt_mutex.create()}) in
  let authenticated token =
    let hash=sha token in match List.find_opt(fun p->p.token_hash=hash) participants with
    | Some p -> p | None -> fail "unknown workspace capability" in
  let handle _ (ic,oc) =
    Lwt.catch(fun () ->
      Lwt_unix.with_timeout 10. (fun () -> Wire.receive ic) >>= fun fields ->
      let op,token,args=match fields with op::token::args->op,token,args|_->fail "malformed workspace request" in
      let p=authenticated token in
      Lwt_mutex.with_lock p.lock (fun () -> match op,args with
        | "fetch",[] -> Store.workspace_get root market p.name >|= fun (_,entries)->["ok";Snapshot.encode entries]
        | "checkpoint",[bytes] -> let entries=Snapshot.decode bytes in
          Store.workspace_set root market p.name ~message:"guest exit checkpoint" entries >|= fun h->["ok";h]
        | "db",["query";name;sql] when String.length sql <= 65536 ->
          let script = Sys.getenv "AGORA_SOURCE"/"scripts/threads/databases.py" in
          let input=json_text (`List(List.map str ["query";name;sql])) in
          Process.run ~timeout:25. ~stdin:input ~cwd:root "python3" [script;root;market;generation]
          >|= fun r -> if r.code=0 then ["ok";r.stdout] else ["error";String.trim r.stderr]
        (* No "exec": a guest's commands all run in the guest, never here. *)
        | _ -> fail "unknown workspace operation") >>= Wire.send oc)
      (fun e -> Wire.send oc ["error";(match e with Error s->s|_->Printexc.to_string e)]) in
  let ip,port=match String.split_on_char ':' listen with [ip;port]->ip,int_of_string port|_->fail "listen must be IPv4:port" in
  Lwt_io.establish_server_with_client_address ~backlog:32
    (Unix.ADDR_INET(Unix.inet_addr_of_string ip,port)) handle >>= fun server ->
  Printf.printf "Agora workspace service ready on %s\n%!" listen;
  let stop,signal=Lwt.wait() in
  let handler _=if Lwt.is_sleeping stop then Lwt.wakeup_later signal () in
  let sigterm=Lwt_unix.on_signal Sys.sigterm handler and sigint=Lwt_unix.on_signal Sys.sigint handler in
  Lwt.finalize(fun ()->stop) (fun ()->Lwt_unix.disable_signal_handler sigterm;Lwt_unix.disable_signal_handler sigint;Lwt_io.shutdown_server server)
