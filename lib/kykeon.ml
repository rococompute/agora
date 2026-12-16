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
(* Operator-owned runtime state; guest checkpoints only contain workspace files. *)
let browser_args root market participant provider =
  let run = Resources.runtime root market in
  let preview = run/"browser-preview" in
  let logs = ["--browser-log-dir";run/"participants"/participant/"browsers"] in
  match Sys.getenv_opt "BROWSER_HOST_ACCESS" with
  | Some "off" -> []
  | access ->
    try ["--browser-preview";String.trim(read preview)] @ logs
    with Sys_error _ when not (Sys.file_exists preview) ->
      match access with
      | Some ("agent" | "viewer" | "devtools") -> "--browser" :: logs
      | Some _ -> fail "BROWSER_HOST_ACCESS must be off, agent, viewer or devtools"
      | None when canonical_agent provider = "gremlin" -> "--browser" :: logs
      | None -> []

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
  let terminal = match provider,args with
    | "claude",["--dangerously-skip-permissions";_] | "codex",["--dangerously-bypass-approvals-and-sandbox";_] -> true
    | _ -> false in
  let argv=[string(field "kykeon" c)/"scripts/agent.sh";provider] @ browser_args root market participant provider @ [
    "--run-dir";run;"--workspace-backend";endpoint;
    "--workspace-token";String.trim(read(dir/"workspace-token"));
    "--market-database";endpoint;"--market-token-file";dir/"workspace-token";
    "--console";(if provider="sh" then "screen" else "raw") ] @ (if terminal then ["--turn-tui";"--env";"KYKEON_TURN_REPLY=/home/agent/work/.agora-worker/reply.json"] else ["--stdin-null"]) @ ["--timeout";"240";"--"]@args in
  let receipt=Resources.process_path root market ("guest-"^participant) in
  let log=run/"console.log" in
  let fd=Unix.openfile log [Unix.O_CREAT;Unix.O_WRONLY;Unix.O_APPEND] 0o600 in
  let on_output text=let bytes=Bytes.of_string text in
    let rec append offset=if offset<Bytes.length bytes then
      let n=Unix.write fd bytes offset (Bytes.length bytes-offset) in
      if n=0 then fail "short console log write" else append(offset+n) in append 0 in
  Lwt.finalize(fun ()->
    Lwt.catch (fun ()->
    let env=Process.environment(("AGORA_PLACEMENT_FILE",dir/"placement.json")::Resources.placement_env c) in
    Process.run ~placement:(dir/"placement.json") ~env ~group:true ~capture_tail:true ~receipt:(receipt,["role",str("guest-"^participant);"log",str log])
      ~on_output ~timeout:420. ~cwd:run "sh" argv >|= fun r ->
    let text=r.stdout^"\n"^r.stderr in
    let contains needle=let n=String.length needle in
      let rec loop i=i+n<=String.length text && (String.sub text i n=needle || loop(i+1)) in loop 0 in
    let outcome=if contains "agent exited with status " then "application"
      else if contains "timeout after " then "timeout" else "crash" in
    let failure = if terminal then Agent_events.native_failure ~provider ~code:r.code text else Agent_events.idle in
    let state,outcome = if failure.state = "error" then failure,"application"
      else Agent_events.decode ~provider ~code:r.code text,outcome in
    [string_of_int r.code;log;outcome] @ Agent_events.fields state)
    (function Lwt_unix.Timeout->Lwt.return(["124";log;"timeout"] @ Agent_events.fields Agent_events.idle)|e->Lwt.fail e))
    (fun ()->Unix.close fd;if Sys.file_exists receipt then Sys.remove receipt;
      (* The turn's rootfs (agent binary, config, this turn's broker token) is
         ~200 MB and not needed once the VM is gone; console.log stays. *)
      let rootfs=run/(provider^"-run.tar") in if Sys.file_exists rootfs then Sys.remove rootfs;
      Lwt.return_unit))
