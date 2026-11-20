open Agora_runtime
open Util
open Lwt.Infix
let count=ref 0
let check name yes = if not yes then fail "FAIL %s" name;incr count;Printf.printf "ok %s\n%!" name
let refused name f = try ignore(f());fail "FAIL %s accepted" name with Error _->incr count;Printf.printf "ok %s\n%!" name
let entry path data = Snapshot.{path;mode=0o644;data=Some data}
let () =
  Unix.putenv "AGORA_HOST" (Unix.realpath(Filename.concat (Filename.dirname Sys.executable_name) "../bin/host.exe"));
  let root=Filename.temp_file "agora-adapters-" ".dir" in Sys.remove root;Unix.mkdir root 0o700;
  Fun.protect ~finally:(fun ()->rm_tree root) (fun () -> Lwt_main.run (
    let bytes="a\000b\255\n" in
    let snapshot=[Snapshot.{path="empty";mode=0o755;data=None};entry "nested/hello.txt" bytes] in
    check "binary workspace wire round trip" (Snapshot.decode(Snapshot.encode snapshot)=snapshot);
    refused "path traversal" (fun ()->Snapshot.validate [entry "../secret" "x"]);
    refused "absolute path" (fun ()->Snapshot.validate [entry "/secret" "x"]);
    refused "host git metadata is reserved" (fun ()->Snapshot.validate [entry ".git/config" "x"]);
    refused "host scratch directory is reserved" (fun ()->Snapshot.validate [entry ".agora-tmp/x" "x"]);
    refused "duplicate entries" (fun ()->Snapshot.validate [entry "x" "a";entry "x" "b"]);
    refused "file/directory collision" (fun ()->Snapshot.validate [entry "x" "a";entry "x/y" "b"]);
    refused "truncated protocol" (fun ()->Wire.decode "\000\000");
    refused "wire trailing data" (fun ()->Wire.decode (Wire.encode ["x"]^"bad"));
    Store.workspace_set root "one" "codex-1" ~message:"first" snapshot >>= fun first ->
    Store.workspace_get root "one" "codex-1" >>= fun (head,entries) ->
    check "real Irmin persisted binary and directory entries" (first=head && List.sort compare entries=List.sort compare snapshot);
    Store.workspace_set root "one" "codex-1" ~message:"second" [entry "other" "changed"] >>= fun second ->
    check "Irmin commit changes" (first<>second);
    Store.history root "one" "codex-1" >>= fun history -> check "prior Irmin versions retained" (List.length history=2);
    Store.workspace_set root "one" "codex-1" ~message:"check without changes" [entry "other" "changed"] >>= fun checked ->
    Store.history root "one" "codex-1" >>= fun history ->
    check "unchanged checkpoints retain their own evidence" (checked<>second && List.length history=3);
    Store.workspace_get root "two" "codex-1" >>= fun (_,empty) -> check "markets do not share workspaces" (empty=[]);
    Store.workspace_get root "one" "claude-1" >>= fun (_,empty) -> check "participants do not share workspaces" (empty=[]);
    let work=root/"work" in Snapshot.materialize work [entry "hello" "persisted"];
    let shell=Osh.session work in
    Process.run ~cwd:work "/bin/echo" ["plain-process"] >>= fun plain ->
    check "native process adapter executes" (plain.code=0 && plain.stdout="plain-process\n");
    Process.run ~cwd:work "/bin/sh" ["-c";"kill -TERM $$"] >>= fun killed ->
    check "native process adapter preserves termination status" (killed.code=143);
    Osh.eval shell "echo from-osh > result" >>= fun r ->
    if r.code<>0 then Printf.eprintf "OSH status=%d stdout=%S stderr=%S redirected=%S\n%!" r.code r.stdout r.stderr (read(work/"result"));
    check "actual OSH parser and redirection execute" (r.code=0 && String.trim(read(work/"result"))="from-osh");
    Osh.eval shell "false" >>= fun r -> check "OSH propagates real command failure" (r.code=1);
    let outside=root/"outside-secret" in write outside "not-readable";
    Osh.argv shell ~stdin:"" ["cat";outside] >>= fun r -> check "command cannot read outside its workspace" (r.code<>0 && not(String.contains r.stdout '-'));
    Osh.argv shell ~stdin:"stdin preserved" ["cat"] >>= fun r -> check "argv adapter preserves stdin" (r.code=0 && r.stdout="stdin preserved");
    Printf.printf "PASS %d adapter assertions\n%!" !count;Lwt.return_unit))
