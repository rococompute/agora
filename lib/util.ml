exception Error of string
let fail fmt = Printf.ksprintf (fun s -> raise (Error s)) fmt
let ( / ) = Filename.concat
let rec mkdir p =
  if not (Sys.file_exists p) then (mkdir (Filename.dirname p); Unix.mkdir p 0o700)
let read p = let ch = open_in_bin p in Fun.protect ~finally:(fun () -> close_in ch)
    (fun () -> really_input_string ch (in_channel_length ch))
let write ?(mode=0o600) p text =
  mkdir (Filename.dirname p);
  let temp = p ^ ".tmp-" ^ string_of_int (Unix.getpid ()) in
  let fd = Unix.openfile temp [Unix.O_WRONLY; Unix.O_CREAT; Unix.O_EXCL] mode in
  Fun.protect ~finally:(fun () -> Unix.close fd; if Sys.file_exists temp then Sys.remove temp)
    (fun () -> let b = Bytes.of_string text in
      let rec loop off = if off < Bytes.length b then
          let n = Unix.write fd b off (Bytes.length b - off) in
          if n = 0 then fail "short write" else loop (off+n) in
      loop 0; Unix.fsync fd; Unix.rename temp p)
let rec rm_tree p =
  match (Unix.lstat p).Unix.st_kind with
  | Unix.S_DIR -> Array.iter (fun n -> rm_tree (p/n)) (Sys.readdir p); Unix.rmdir p
  | _ -> Unix.unlink p
let valid_id s =
  let letter c = c >= 'a' && c <= 'z' in
  String.length s > 0 && String.length s <= 40 && letter s.[0] &&
  String.for_all (fun c -> letter c || c >= '0' && c <= '9' || c = '-') s
let id s = if not (valid_id s) then fail "invalid id %S (use 1–40 lowercase letters, digits or hyphens)" s
let hex s = String.concat "" (List.init (String.length s) (fun i -> Printf.sprintf "%02x" (Char.code s.[i])))
let sha s = Digestif.SHA256.(to_hex (digest_string s))
let json s = try Yojson.Safe.from_string s with _ -> fail "invalid JSON"
let json_text = Yojson.Safe.to_string
let field name j = try List.assoc name (Yojson.Safe.Util.to_assoc j) with _ -> fail "missing field %s" name
let string j = try Yojson.Safe.Util.to_string j with _ -> fail "expected string"
let int j = try Yojson.Safe.Util.to_int j with _ -> fail "expected integer"
let strings j = try List.map string (Yojson.Safe.Util.to_list j) with _ -> fail "expected string list"
let str s = `String s
let now () = Unix.gettimeofday ()
let canonical p = Unix.realpath p
let random_token () =
  let ch = open_in_bin "/dev/urandom" in
  Fun.protect ~finally:(fun () -> close_in ch) (fun () -> hex (really_input_string ch 32))
let within ~root path =
  path = root || String.starts_with ~prefix:(root ^ "/") path
let safe_cwd root rel =
  let p = canonical (root/rel) in
  if not (within ~root p) then fail "working directory leaves the workspace"; p

let lease_held path =
  try
    let fd = Unix.openfile path [Unix.O_RDONLY] 0 in
    Fun.protect ~finally:(fun () -> Unix.close fd) (fun () ->
      try Unix.lockf fd Unix.F_TEST 0; Some false with
      | Unix.Unix_error ((Unix.EACCES | Unix.EAGAIN),_,_) -> Some true)
  with Unix.Unix_error _ -> None

let canonical_agent = function "mini-soma-agent" -> "gremlin" | name -> name
