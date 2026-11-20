(* Preserve explicit network-failure context for the same pending request.
   This is a new headless invocation; it does not pretend to restore a CLI's
   native session database, which Kykeon's workspace protocol does not cover. *)
open Util
open Lwt.Infix
let path root market participant =
  id participant;Resources.runtime root market/"participants"/participant/"continuation.json"
let context_path = ".agora-worker/previous-turn.txt"
let tail path limit =
  let ch=open_in_bin path in
  Fun.protect ~finally:(fun ()->close_in ch) (fun ()->
    let length=in_channel_length ch in
    let size=min length limit in seek_in ch (length-size);really_input_string ch size)
let pending root market participant rid =
  let p=path root market participant in
  if Sys.file_exists p && string(field "request" (json(read p)))=rid then ["continue"] else []
let record root market participant rid log reason =
  let turns=Resources.runtime root market/"participants"/participant/"turns" |> canonical in
  let log=canonical log in
  if not(within ~root:turns log) then fail "turn log is outside the participant runtime";
  Store.workspace_get root market participant >>= fun (_,entries) ->
  let previous=List.find_map(fun (e:Snapshot.entry)->if e.path=context_path then e.data else None) entries
    |> Option.value ~default:"" in
  let limit=128*1024 in
  let text=previous^"\n--- prior invocation ---\n"^tail log limit in
  let text=if String.length text<=limit then text else
    "[Earlier output omitted; original request and checkpointed files remain authoritative.]\n"^
    String.sub text (String.length text-limit) limit in
  (* A failed invocation's draft reply is history, not a new successful
     delivery. The continued agent must explicitly write its own reply. *)
  let entries=List.filter(fun(e:Snapshot.entry)->e.path<>context_path && e.path<>".agora-worker/reply.json") entries @
    [Snapshot.{path=context_path;mode=0o600;data=Some text}] in
  Store.workspace_set root market participant ~message:("network failure context "^rid) entries >|= fun _->
  write(path root market participant) (json_text(`Assoc["request",str rid;"reason",str reason;"log",str log;"at",`Float(now())]));
  let receipt=Resources.process_path root market ("worker-"^participant) in
  Option.iter(fun owner->Resources.update receipt owner ["transient",str reason;"request",str rid])
    (Sys.getenv_opt "AGORA_PROCESS_OWNER")
