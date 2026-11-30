(* Provisioning adapter only. Soma chooses when a turn starts and whether its
   result can be submitted. Kykeon remains unaware of Irmin and OSH. *)
open Util
open Lwt.Infix
let lease root market participant f =
  id participant;
  let dir=Resources.runtime root market/"participants"/participant in
  let fd=Unix.openfile (dir/"turn.lock") [Unix.O_CREAT;Unix.O_RDWR;Unix.O_CLOEXEC] 0o600 in
  (try Unix.lockf fd Unix.F_TLOCK 0 with _->Unix.close fd;fail "participant already has an active workspace operation");
  Lwt.finalize f (fun ()->Unix.close fd;Lwt.return_unit)
(* A model turn may run until shortly before the deadline of the Pantheon
   request it answers, so a slow provider (Grok Build spends 70-160 s on a
   single reasoning call) is not cut off while its request still has minutes
   left. The margin leaves time to submit the result. A turn without a live
   request deadline (manual `participant exec`, a request that already
   expired) keeps the fixed default; the cap bounds a runaway turn. *)
let default_turn_seconds=240
let submit_margin_seconds=30
let min_turn_seconds=60
let max_turn_seconds=1800
let turn_seconds ~now ~deadline =
  match deadline with
  | Some d when d>now -> max min_turn_seconds (min max_turn_seconds (d-now-submit_margin_seconds))
  | _ -> default_turn_seconds
let request_deadline root market participant =
  let dir=Resources.runtime root market/"participants"/participant in
  let read_trim p=try Some(String.trim(read p)) with Sys_error _->None in
  match read_trim(dir/"active-request") with
  | None | Some "" -> None
  | Some rid when String.contains rid '/' || String.contains rid '.' -> None
  | Some rid -> Option.bind
      (read_trim(Pantheon.net root market/".standalone"/participant/"inbox"/rid/"deadline"))
      int_of_string_opt
let turn root market participant args =
  id participant;
  let c=Resources.config root market in
  let members=Yojson.Safe.Util.to_list(field "participants" c) in
  let member=match List.find_opt(fun j->string(field "name" j)=participant) members with
    | Some j->j | None->fail "unknown participant" in
  let provider=string(field "provider" member) in
  let dir=Resources.runtime root market/"participants"/participant in
  lease root market participant (fun ()->
  let nonce=String.sub(random_token()) 0 12 in
  let run=dir/"turns"/nonce in mkdir run;
  let endpoint=string(field "gateway" c)^":"^string_of_int(int(field "rpc_port" c)) in
  let deadline=if provider="sh" then None else request_deadline root market participant in
  let now=int_of_float(Unix.time()) in
  let seconds=turn_seconds ~now ~deadline in
  let argv=[string(field "kykeon" c)/"scripts/agent.sh";provider;
    "--run-dir";run;"--workspace-backend";endpoint;
    "--workspace-token";String.trim(read(dir/"workspace-token"));
    "--console";(if provider="sh" then "screen" else "raw");"--stdin-null";"--timeout";string_of_int seconds;"--"]@args in
  let receipt=Resources.process_path root market ("guest-"^participant) in
  let log=run/"console.log" in
  let fd=Unix.openfile log [Unix.O_CREAT;Unix.O_WRONLY;Unix.O_APPEND] 0o600 in
  let on_output text=let bytes=Bytes.of_string text in
    let rec append offset=if offset<Bytes.length bytes then
      let n=Unix.write fd bytes offset (Bytes.length bytes-offset) in
      if n=0 then fail "short console log write" else append(offset+n) in append 0 in
  on_output(Printf.sprintf "agora: guest timeout %ds (%s)\n" seconds
    (match deadline with
     | Some d when d>now -> Printf.sprintf "request deadline in %ds, %ds kept for submission" (d-now) submit_margin_seconds
     | Some _ -> "request deadline already passed; default"
     | None -> "no request deadline; default"));
  Lwt.finalize(fun ()->
    Lwt.catch (fun ()->
    Process.run ~group:true ~capture_tail:true ~receipt:(receipt,["role",str("guest-"^participant);"log",str log])
      ~on_output ~timeout:(float_of_int(seconds+180)) ~cwd:run "sh" argv >|= fun r ->
    let text=r.stdout^"\n"^r.stderr in
    let contains needle=let n=String.length needle in
      let rec loop i=i+n<=String.length text && (String.sub text i n=needle || loop(i+1)) in loop 0 in
    let outcome=if contains "agent exited with status " then "application"
      else if contains "timeout after " then "timeout" else "crash" in
    [string_of_int r.code;log;outcome] @ Agent_events.fields(Agent_events.decode ~provider ~code:r.code (r.stdout^"\n"^r.stderr)))
    (function Lwt_unix.Timeout->Lwt.return(["124";log;"timeout"] @ Agent_events.fields Agent_events.idle)|e->Lwt.fail e))
    (fun ()->Unix.close fd;if Sys.file_exists receipt then Sys.remove receipt;
      (* The turn's rootfs (agent binary, config, this turn's broker token) is
         ~200 MB and not needed once the VM is gone; console.log stays. *)
      let rootfs=run/(provider^"-run.tar") in if Sys.file_exists rootfs then Sys.remove rootfs;
      Lwt.return_unit))
