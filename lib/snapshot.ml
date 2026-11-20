open Util
type entry = { path : string; mode : int; data : string option }
let max_entries = 4096
let max_file = 8 * 1024 * 1024
let path_parts p =
  let parts = String.split_on_char '/' p in
  if p = "" || String.contains p '\000' || List.exists (fun p -> p="" || p="." || p="..") parts
  then fail "invalid workspace path %S" p;
  parts
let validate entries =
  if List.length entries > max_entries then fail "workspace exceeds 4096 entries";
  let seen = Hashtbl.create 32 and bytes = ref 0 in
  List.iter (fun e ->
    let parts=path_parts e.path in
    if List.mem (List.hd parts) [".git";".agora-tmp"] then fail "reserved workspace metadata: %s" e.path;
    if Hashtbl.mem seen e.path then fail "duplicate workspace path %s" e.path;
    Hashtbl.add seen e.path e;
    if e.mode < 0 || e.mode land (lnot 0o777) <> 0 then fail "unsupported file mode";
    Option.iter (fun s -> if String.length s > max_file then fail "file exceeds 8 MiB: %s" e.path;
      bytes := !bytes + String.length s) e.data) entries;
  if !bytes > 48 * 1024 * 1024 then fail "workspace exceeds 48 MiB";
  List.iter (fun e ->
    let rec parents = function [] | [_] -> () | xs ->
      let parent = List.rev (List.tl (List.rev xs)) in
      (match Hashtbl.find_opt seen (String.concat "/" parent) with
       | Some {data=Some _;_} -> fail "file used as directory" | _ -> ()); parents parent in
    parents (path_parts e.path)) entries
let encode entries =
  validate entries;
  Wire.encode ("workspace-v1" :: List.concat_map (fun e ->
    [e.path; string_of_int e.mode; (if Option.is_some e.data then "file" else "directory");
     Option.value ~default:"" e.data]) entries)
let decode bytes =
  let rec parse = function
    | [] -> []
    | path::mode::kind::data::rest ->
      let mode = try int_of_string mode with _ -> fail "invalid mode" in
      let data = match kind with "file" -> Some data | "directory" when data="" -> None
        | _ -> fail "unsupported workspace entry type" in
      {path;mode;data} :: parse rest
    | _ -> fail "malformed workspace snapshot" in
  let entries = match Wire.decode bytes with "workspace-v1"::rest -> parse rest | _ -> fail "unknown workspace format" in
  validate entries; entries
let read_directory ?(exclude=[]) root =
  let total = ref 0 and count = ref 0 in
  let rec walk rel =
    let p = if rel="" then root else root/rel in
    let st = Unix.lstat p in
    if rel<>"" then incr count;
    if !count > max_entries then fail "workspace exceeds 4096 entries";
    match st.Unix.st_kind with
    | Unix.S_DIR ->
      let children = Sys.readdir p |> Array.to_list |> List.sort String.compare in
      let entries = List.concat_map (fun name -> if rel="" && List.mem name exclude then [] else
        walk (if rel="" then name else rel ^ "/" ^ name)) children in
      if rel="" then entries else {path=rel;mode=st.st_perm land 0o777;data=None}::entries
    | Unix.S_REG ->
      if st.st_size > max_file then fail "file exceeds 8 MiB: %s" rel;
      total := !total + st.st_size; if !total > 48 * 1024 * 1024 then fail "workspace exceeds 48 MiB";
      [{path=rel;mode=st.st_perm land 0o777;data=Some (read p)}]
    | _ -> fail "workspace accepts regular files and directories only: %s" rel in
  let result = walk "" in validate result; result
let materialize root entries =
  validate entries; mkdir root;
  if Array.length (Sys.readdir root) <> 0 then fail "materialization destination must be empty";
  List.iter (fun e ->
    let p = List.fold_left ( / ) root (path_parts e.path) in
    match e.data with
    | None -> mkdir p
    | Some s -> mkdir (Filename.dirname p); write ~mode:e.mode p s) entries;
  (* Set directory permissions last so read-only directories can be restored. *)
  List.iter (fun e -> Unix.chmod (root/e.path) e.mode) (List.rev entries)
