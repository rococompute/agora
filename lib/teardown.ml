(* Teardown: removing a market Agora is done with. The controller has already
   marked it "tearing-down" (maintenance repairs only running markets) and
   stopped its workers, processes and nodes, under the market's lifecycle
   lock. This ends anything of the market that outlived them, such as a
   durable agent's tmux session or a VM or service that lost its supervisor,
   then removes the market: its registry entry, its workspace history and its
   runtime directory. Nothing is archived. With the market gone from the
   catalog there is nothing for maintenance to restart, and C12 closes the
   market's workspace. *)
open Util
open Lwt.Infix

(* [dir] as a path in a command line: followed by '/', a space or the end *)
let names dir args =
  let n=String.length dir and m=String.length args in
  let rec at i = match String.index_from_opt args i dir.[0] with
    | None -> false
    | Some j -> (j+n<=m && String.sub args j n=dir && (j+n=m || args.[j+n]='/' || args.[j+n]=' ')) || at (j+1) in
  n>0 && at 0

(* Durable sessions whose pane runs from the market's runtime. *)
let sessions dir =
  Lwt.catch (fun () ->
    Durable.tmux ["list-panes";"-a";"-F";"#{session_name}\t#{pane_start_command}"] >|= fun r ->
    if r.code<>0 then [] else
    String.split_on_char '\n' r.stdout |> List.filter_map (fun line ->
      match String.index_opt line '\t' with
      | Some i when names dir (String.sub line i (String.length line-i)) -> Some (String.sub line 0 i)
      | _ -> None) |> List.sort_uniq String.compare)
    (fun _ -> Lwt.return [])

(* Processes whose command line names the market's runtime. *)
let leftovers dir =
  Process.run ~timeout:10. ~cwd:"/" "/bin/ps" ["-axww";"-o";"pid=,comm=,args="] >|= fun r ->
  let self=Unix.getpid() in
  String.split_on_char '\n' r.stdout |> List.filter_map (fun line ->
    match String.split_on_char ' ' (String.trim line) |> List.filter ((<>) "") with
    | pid::comm::_ when names dir line ->
      (match int_of_string_opt pid with Some p when p>1 && p<>self -> Some (p,Filename.basename comm) | _ -> None)
    | _ -> None)

let alive pid = try Unix.kill pid 0;true with Unix.Unix_error _ -> false

let end_processes dir =
  leftovers dir >>= fun found ->
  List.iter (fun (p,_) -> try Unix.kill p Sys.sigterm with _ -> ()) found;
  (* solo5-vmnet stops its guest and releases the interface on SIGTERM *)
  let rec wait n = if n>0 && List.exists (fun (p,_) -> alive p) found then Lwt_unix.sleep 0.1 >>= fun () -> wait (n-1)
    else Lwt.return_unit in
  wait 50 >|= fun () ->
  List.iter (fun (p,_) -> if alive p then try Unix.kill p Sys.sigkill with _ -> ()) found;
  found

let run root market =
  let dir=Resources.runtime root market in
  sessions dir >>= fun s ->
  Lwt_list.iter_s (fun name -> Durable.tmux ["kill-session";"-t";"="^name] >|= fun _ -> ()) s >>= fun () ->
  end_processes dir >>= fun found ->
  Store.forget root market >|= fun branches ->
  if Sys.file_exists dir then rm_tree dir;
  (if s=[] then [] else ["ended durable sessions: "^String.concat ", " s]) @
  (if found=[] then [] else ["ended leftover processes: "^String.concat ", " (List.map (fun (p,c)->c^" "^string_of_int p) found)]) @
  ["removed the registry entry, "^string_of_int branches^" workspace histories and "^dir]
