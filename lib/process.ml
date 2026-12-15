open Util
open Lwt.Infix
type result = { code:int; stdout:string; stderr:string }
let status = function Unix.WEXITED n -> n | Unix.WSIGNALED n | Unix.WSTOPPED n ->
  (* OCaml's Sys.sig* values are abstract negative identifiers, not POSIX
     signal numbers. Preserve conventional status for common termination. *)
  128 + Option.value ~default:0 (List.assoc_opt n
    [Sys.sighup,1;Sys.sigint,2;Sys.sigquit,3;Sys.sigill,4;Sys.sigabrt,6;
     Sys.sigfpe,8;Sys.sigkill,9;Sys.sigsegv,11;Sys.sigpipe,13;Sys.sigalrm,14;Sys.sigterm,15])
(* Waiting for admission consumes no guest execution time. Only a live lease
   can pause the watchdog. A dead selector leaves an unlocked receipt. *)
let with_timeout placement seconds work =
  match placement with
  | None -> Lwt_unix.with_timeout seconds work
  | Some path ->
    let waiting () = lease_held path = Some true &&
      (try Yojson.Safe.Util.member "state" (json(read path)) = str "waiting"
       with Sys_error _ | Error _ -> false) in
    let rec timer remaining =
      if remaining <= 0. then Lwt.fail Lwt_unix.Timeout else
      let interval = min 1. remaining in
      Lwt_unix.sleep interval >>= fun () ->
      timer (if waiting() then remaining else remaining -. interval) in
    Lwt.pick [work(); timer seconds]

let run ?placement ?(timeout=120.) ?(stdin="") ?env ?(group=false) ?receipt ?(capture_tail=false) ?(capture_limit=2*1024*1024) ?(on_spawn=(fun _ _->())) ?(on_output=(fun _->())) ~cwd prog args =
  if capture_limit<1 then invalid_arg "capture_limit must be positive";
  let owner=random_token() in
  Option.iter(fun(path,metadata)->Resources.pending path owner prog args metadata) receipt;
  let prog,args=if group then
    let host=match Sys.getenv_opt "AGORA_HOST" with Some p->p|None->fail "AGORA_HOST required for supervised commands" in
    host,["supervise";owner] @ (match receipt with None->[]|Some(path,_)->["--receipt";path]) @ (prog::args) else prog,args in
  let command = prog,Array.of_list (prog::args) in
  Lwt_process.with_process_full ?env ~cwd command (fun p ->
    on_spawn p#pid owner;
    Lwt.finalize(fun ()->with_timeout placement timeout (fun ()->
    let input = Lwt.catch (fun () -> Lwt_io.write p#stdin stdin >>= fun () -> Lwt_io.close p#stdin)
        (fun _ -> Lwt.return_unit) in
    let read channel =
      let b = Buffer.create 1024 in
      let rec loop () = Lwt_io.read ~count:4096 channel >>= function
        | "" -> Lwt.return (Buffer.contents b)
        | s ->
          on_output s;
          if Buffer.length b + String.length s > capture_limit then
            if capture_tail then begin
              (* Keep a bounded recent tail; trim half at a time so long
                 JSON streams don't cause quadratic copying or VM kills. *)
              let text=Buffer.contents b ^ s in
              let keep=max 1 Stdlib.(capture_limit / 2) in
              Buffer.clear b;Buffer.add_substring b text (String.length text-keep) keep;loop ()
            end else (p#terminate; Lwt.fail (Error "process output exceeded capture limit"))
          else (Buffer.add_string b s; loop ()) in loop () in
    Lwt.both input (Lwt.both (read p#stdout) (read p#stderr)) >>= fun (_, (stdout,stderr)) ->
    p#status >|= fun code -> {code=status code;stdout;stderr}))
    (fun ()->if group then (try Unix.kill (-p#pid) Sys.sigkill with _->());
      p#terminate;Lwt.return_unit))
let checked ?timeout ?stdin ?env ~cwd prog args =
  run ?timeout ?stdin ?env ~cwd prog args >>= fun r ->
  if r.code=0 then Lwt.return r.stdout else Lwt.fail (Error (Printf.sprintf "%s exited %d: %s%s" prog r.code r.stderr r.stdout))
let environment values =
  let names = List.map fst values in
  let inherited = Array.to_list (Unix.environment ()) |> List.filter (fun s ->
    let key = match String.index_opt s '=' with None -> s | Some i -> String.sub s 0 i in
    not (List.mem key names)) in
  Array.of_list (inherited @ List.map (fun (k,v) -> k^"="^v) values)
