open Agora_runtime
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
  | _::"check"::checkout::command::[] ->
    let temp=Filename.temp_file "agora-check-" ".dir" in Sys.remove temp;Unix.mkdir temp 0o700;
    let code=Fun.protect ~finally:(fun ()->Util.rm_tree temp) (fun ()->
      Snapshot.materialize temp (Snapshot.read_directory ~exclude:[".git"] checkout);
      let shell=Osh.session temp in
      let r=Lwt_main.run(Osh.argv shell ~stdin:"" ["sh";"-c";command]) in
      print_string r.stdout;prerr_string r.stderr;r.code) in exit code
  | _ -> prerr_endline "agora-host: internal adapter command";exit 2
  with e -> prerr_endline ("agora-host: "^Printexc.to_string e);exit 2
