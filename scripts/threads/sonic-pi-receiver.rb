# Run this buffer once in Sonic Pi on the Agora coordinator.
# Enable incoming OSC in Preferences and keep input restricted to localhost.
decks = {}
completed = {}
live_loop :agora_sonic_receiver do
  use_real_time
  port, nonce, session, op, deck, path, gain, offset, speed, beats, bpm = sync "/osc:127.0.0.1:*/agora/sonic"
  if completed.key?(nonce)
    osc_send "127.0.0.1", port, "/agora/ack", nonce, completed[nonce]
    next
  end
  key = [session, deck]
  begin
    use_bpm bpm || 120
    case op
    when "preload"
      load_sample path
    when "play"
      load_sample path
      previous = decks[key]
      decks[key] = sample path, start: offset, rate: speed, amp: gain
      kill previous if previous
    when "reset"
      ["a", "b"].each do |name|
        previous = decks.delete([session, name])
        kill previous if previous
      end
    when "stop"
      previous = decks.delete(key)
      kill previous if previous
    when "gain"
      control decks.fetch(key), amp_slide: beats, amp: gain
    when "crossfade"
      other = decks.fetch([session, deck == "a" ? "b" : "a"])
      target = decks.fetch(key)
      control other, amp_slide: beats, amp: 0
      control target, amp_slide: beats, amp: 1
    end
    result = "ok"
  rescue StandardError => error
    puts error.message
    result = "error"
  end
  completed[nonce] = result
  completed.shift if completed.size > 256
  osc_send "127.0.0.1", port, "/agora/ack", nonce, result
end
