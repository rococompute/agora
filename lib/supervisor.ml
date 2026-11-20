(* Process facts only: the Soma service decides whether to restart. *)
open Util
let run owner receipt program args =
  (* Standalone already creates a process group, whose leader cannot setsid. *)
  (try ignore(Unix.setsid()) with Unix.Unix_error(Unix.EPERM,_,_)->());
  let record values=Option.iter(fun path->Resources.update path owner values) receipt in
  record ["pid",`Int(Unix.getpid());"state",str "running";"at",`Float(now())];
  Unix.putenv "AGORA_PROCESS_OWNER" owner;
  let code=try
    let pid=Unix.create_process program (Array.of_list(program::args)) Unix.stdin Unix.stdout Unix.stderr in
    record ["child",`Int pid];
    let rec wait ()=try snd(Unix.waitpid [] pid) with Unix.Unix_error(Unix.EINTR,_,_)->wait() in
    Process.status(wait())
  with e->prerr_endline(Printexc.to_string e);127 in
  record ["state",str "exited";"code",`Int code;"at",`Float(now())];
  (* Backends can outlive a killed native child. Retire this owned group
     before releasing its supervisor; guest VMs have their own groups. *)
  Sys.set_signal Sys.sigterm Sys.Signal_ignore;
  (try Unix.kill (-Unix.getpid()) Sys.sigterm with _->());
  exit code
