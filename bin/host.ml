open Agora_runtime
let () =
  try match Array.to_list Sys.argv with
  | _::"supervise"::_owner::program::args ->
    ignore(Unix.setsid());
    let pid=Unix.create_process program (Array.of_list(program::args)) Unix.stdin Unix.stdout Unix.stderr in
    let _,status=Unix.waitpid [] pid in exit(Process.status status)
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
