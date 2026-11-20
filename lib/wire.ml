open Util
let max_frame = 64 * 1024 * 1024
let put_int b n =
  if n < 0 then fail "negative wire length";
  List.iter (fun shift -> Buffer.add_char b (Char.chr ((n lsr shift) land 255))) [24;16;8;0]
let encode fields =
  let b = Buffer.create 256 in put_int b (List.length fields);
  List.iter (fun s -> put_int b (String.length s); Buffer.add_string b s) fields;
  if Buffer.length b > max_frame then fail "workspace message exceeds 64 MiB";
  Buffer.contents b
let decode s =
  if String.length s > max_frame then fail "workspace message exceeds 64 MiB";
  let off = ref 0 in
  let get_int () =
    if !off + 4 > String.length s then fail "truncated wire message";
    let n = ref 0 in for _ = 1 to 4 do n := (!n lsl 8) lor Char.code s.[!off]; incr off done;
    if !n < 0 || !n > max_frame then fail "invalid wire length"; !n in
  let count = get_int () in if count > 32768 then fail "too many wire fields";
  let fields = List.init count (fun _ -> let n = get_int () in
    if n > String.length s - !off then fail "truncated wire field";
    let v = String.sub s !off n in off := !off + n; v) in
  if !off <> String.length s then fail "trailing wire bytes"; fields
let header n = let b = Buffer.create 4 in put_int b n; Buffer.contents b
let receive ic =
  let open Lwt.Infix in
  let h = Bytes.create 4 in Lwt_io.read_into_exactly ic h 0 4 >>= fun () ->
  let n = ref 0 in Bytes.iter (fun c -> n := (!n lsl 8) lor Char.code c) h;
  if !n < 0 || !n > max_frame then Lwt.fail (Error "frame exceeds limit") else
  let b = Bytes.create !n in Lwt_io.read_into_exactly ic b 0 !n >|= fun () -> decode (Bytes.to_string b)
let send oc fields =
  let open Lwt.Infix in let s = encode fields in
  Lwt_io.write oc (header (String.length s) ^ s) >>= fun () -> Lwt_io.flush oc
