(* Explicitly model-free transport fixture. Its canned task reply is a
   test input, never a production worker fallback or approval policy. *)
open Agora_runtime
open Util
open Lwt.Infix
let () =
  if Array.length Sys.argv<>3 then fail "usage: inbox_roundtrip ROOT MARKET";
  let root=canonical Sys.argv.(1) and market=Sys.argv.(2) in
  Lwt_main.run(
    let members=Resources.config root market |> field "participants" |> Yojson.Safe.Util.to_list in
    let rec find = function
      | [] -> Lwt.fail(Error "no live answer request for transport fixture")
      | member::rest -> let name=string(field "name" member) in
        Pantheon.wait root market name >>= function
        | rid::"answer"::_ -> Lwt.return(name,rid)
        | _ -> find rest in
    find members >>= fun (participant,rid) ->
    Pantheon.wait root market participant >>= fun recovered ->
    if List.hd recovered<>rid then fail "claimed request was stranded after a worker restart";
    Pantheon.request_workspace root market participant rid >>= fun () ->
    Store.workspace_get root market participant >>= fun (_,entries) ->
    if not(List.exists(fun e->e.Snapshot.path=".agora-worker/request.md") entries) then fail "missing request prompt";
    let reply=json_text(`Assoc["task",str "Append a harmless fixture line to README.md. Preserve its existing text.";
      "repo",str "project";"context",`List[str "README.md"]]) in
    Kykeon.turn root market participant ["-c";"printf '%s' "^Filename.quote reply^" > .agora-worker/reply.json"] >>= fun result ->
    if List.hd result<>"0" then fail "fixture guest failed: %s" (String.concat " " result);
    Pantheon.request_workspace root market participant rid >>= fun ()->
    Store.workspace_get root market participant >>= fun (_,recovered) ->
    if not(List.exists(fun e->e.Snapshot.path=".agora-worker/reply.json" && e.Snapshot.data=Some reply) recovered)
    then fail "request recovery discarded its Irmin checkpoint";
    Pantheon.submit root market participant rid "answer" >>= fun () ->
    (* a result for a request that is gone is dropped, not a failure *)
    Pantheon.submit root market participant rid "answer" >>= fun () ->
    let rec patch fuel =
      let rec scan = function
        | [] -> Lwt.return_none
        | member::rest -> let name=string(field "name" member) in
          Pantheon.wait root market name >>= function
          | rid::"patch"::_ -> Lwt.return_some(name,rid)
          | _ -> scan rest in
      scan members >>= function Some result->Lwt.return result
      | None when fuel>0 -> Lwt_unix.sleep 1. >>= fun ()->patch(fuel-1)
      | None -> Lwt.fail(Error "no actual Pantheon patch request after fixture task") in
    patch 20 >>= fun (participant,rid) ->
    Pantheon.request_workspace root market participant rid >>= fun () ->
    let reply=json_text(`Assoc["title",str "Transport fixture";"note",str "Model-free transport test patch"]) in
    Kykeon.turn root market participant ["-c";"printf 'Fixture contribution.\\n' >> README.md; printf '%s' "^
      Filename.quote reply^" > .agora-worker/reply.json"] >>= fun result ->
    if List.hd result<>"0" then fail "patch fixture guest failed";
    Pantheon.submit root market participant rid "patch" >|= fun () ->
    print_endline "PASS real Pantheon answer and patch inboxes -> Irmin -> Kykeon guest -> authenticated Pantheon submission (zero model calls)")
