(* Provisioning adapter only. Soma chooses when a turn starts and whether its
   result can be submitted. Kykeon remains unaware of Irmin and OSH. *)
open Util
open Lwt.Infix
let turn root market participant args =
  id participant;
  let c=Resources.config root market in
  let members=Yojson.Safe.Util.to_list(field "participants" c) in
  let member=match List.find_opt(fun j->string(field "name" j)=participant) members with
    | Some j->j | None->fail "unknown participant" in
  let provider=string(field "provider" member) in
  let dir=Resources.runtime root market/"participants"/participant in
  let nonce=String.sub(random_token()) 0 12 in
  let run=dir/"turns"/nonce in mkdir run;
  let endpoint=string(field "gateway" c)^":"^string_of_int(int(field "rpc_port" c)) in
  let argv=[string(field "kykeon" c)/"scripts/agent.sh";provider;
    "--run-dir";run;"--workspace-backend";endpoint;
    "--workspace-token";String.trim(read(dir/"workspace-token"));
    "--console";"screen";"--timeout";"240";"--"]@args in
  let receipt=Resources.process_path root market ("guest-"^participant) in
  let on_spawn pid owner=write receipt (json_text(`Assoc["pid",`Int pid;"owner",str owner;
    "role",str("guest-"^participant);"log",str(run/"console.log")])) in
  Lwt.finalize(fun ()->
    Process.run ~group:true ~on_spawn ~timeout:420. ~cwd:run "sh" argv >|= fun r ->
    write(run/"console.log") (r.stdout^r.stderr);
    [string_of_int r.code;run/"console.log"])
    (fun ()->if Sys.file_exists receipt then Sys.remove receipt;Lwt.return_unit)
