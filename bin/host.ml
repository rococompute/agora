open Agora_runtime
let contains s sub =
  let n=String.length sub in
  let rec go i=i+n<=String.length s && (String.sub s i n=sub || go(i+1)) in go 0
let () =
  try match Array.to_list Sys.argv with
  | _::"supervise"::owner::"--receipt"::receipt::program::args ->
    Supervisor.run owner (Some receipt) program args
  | _::"supervise"::owner::program::args -> Supervisor.run owner None program args
  | _::"managed-node"::root::market::"node"::home::args ->
    let participant=Filename.basename home in Util.id participant;
    let program=Util.string(Util.field "node" (Resources.config root market)) in
    let args="node"::home::args and owner=Util.random_token() in
    let receipt=Resources.process_path root market ("node-"^participant) in
    Resources.pending receipt owner program args ["role",Util.str("node-"^participant);"log",Util.str(Util.(home/"node.log"))];
    let host=Resources.host() in
    Unix.execv host (Array.of_list(host::"supervise"::owner::"--receipt"::receipt::program::args))
  | _::"workspace-service"::root::market::listen::[] -> Lwt_main.run(Workspaces.serve root market listen)
  | _::"check"::kykeon::checkout::command::dest when List.length dest <= 1 ->
    let receipt=match dest with
      | [dir] ->
        Util.mkdir dir;
        let path=Filename.temp_file ~temp_dir:dir "market-ci." "" in
        let ch=open_out_gen [Open_wronly;Open_append;Open_binary] 0o600 path in
        Unix.lockf (Unix.descr_of_out_channel ch) Unix.F_TLOCK 0;
        Printf.fprintf ch "Build requested by %s at %s UTC\n%!" (Unix.gethostname())
          (let t=Unix.gmtime(Unix.time()) in Printf.sprintf "%04d-%02d-%02d %02d:%02d:%02d"
            (t.tm_year+1900) (t.tm_mon+1) t.tm_mday t.tm_hour t.tm_min t.tm_sec);
        Some(path,ch)
      | _ -> None in
    let record text=Option.iter(fun (_,ch)->output_string ch text;flush ch) receipt in
    let finished=ref false in
    at_exit(fun ()->if not !finished then record "Build interrupted before a result\n";
      Option.iter (fun (_,ch)->close_out_noerr ch) receipt);
    (* CI runs a bid's own code, so it runs in a Kykeon guest like every agent
       turn: the checkout is copied into the workspace, nothing comes back,
       and the guest's exit status is the verdict. Nothing runs on the host. *)
    let temp=Filename.temp_file "agora-check-" ".dir" in Sys.remove temp;Unix.mkdir temp 0o700;
    let code=Fun.protect ~finally:(fun ()->Util.rm_tree temp) (fun ()->
      let work=Util.(temp/"work") and run=Util.(temp/"run") in Unix.mkdir work 0o700;Unix.mkdir run 0o700;
      Snapshot.materialize work (Snapshot.read_directory ~exclude:[".git"] checkout);
      let placement=match receipt with Some(path,_)->["AGORA_PLACEMENT_LOG",path]|None->[] in
      let lease=Util.(run/"placement.json") in
      let env=Process.environment(("AGORA_PLACEMENT_FILE",lease)::("KYKEON_JJ","0")::placement) in
      let timeout=if Sys.getenv_opt "AGORA_COMPUTE_HVT" <> None then 3500. else 240. in
      let r=Lwt_main.run(Process.run ~placement:lease ~timeout ~env ~cwd:run "sh"
        [Util.(kykeon/"scripts/agent.sh");"sh";"--run-dir";run;"--workspace-dir";work;
         "--console";"raw";"--stdin-null";"--timeout";"180";"--";"-c";command]) in
      (* the console holds boot logs around the command's output: report the
         output alone, or the end of the console when the guest failed *)
      let lines=String.split_on_char '\n' (r.stdout^r.stderr) in
      let rec after=function [] -> None | l::rest ->
        if contains l "[application] exec " then Some rest else after rest in
      let rec until acc=function [] -> List.rev acc | l::rest ->
        if contains l "----- screen (final) -----" then List.rev acc else until (l::acc) rest in
      let output=match after lines with
        | Some rest -> String.concat "\n" (until [] rest)
        | None -> let n=List.length lines in String.concat "\n" (List.filteri(fun i _->i>=n-40) lines) in
      let timed_out=contains (r.stdout^r.stderr) "] timeout after " in
      record (output^"\n");
      print_string output;
      if timed_out then (prerr_endline "agora: the check timed out in its Kykeon guest (180 s)";124) else r.code) in
    record (Printf.sprintf "Build exited with status %d\n" code); finished:=true; exit code
  | _ -> prerr_endline "agora-host: internal adapter command";exit 2
  with e -> prerr_endline ("agora-host: "^Printexc.to_string e);exit 2
