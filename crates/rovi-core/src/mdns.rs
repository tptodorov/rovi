//! Minimal mDNS responder: answers an `A` question for the car's own `<host>.local` name.
//!
//! Pure bytes in, bytes out, so it is host-tested; the firmware owns the multicast socket. Answers go to
//! the multicast group (RFC 6762 section 6), so the ID is 0 and the question is not echoed.

/// Build the response to `query` if it asks for `<host>.local` (type A or ANY, class IN), else `None`.
/// `host` is the label without `.local`; matching is ASCII case-insensitive. Returns the length written to `out`.
pub fn answer(query: &[u8], host: &[u8], ip: [u8; 4], out: &mut [u8]) -> Option<usize> {
    if ip == [0; 4] || query.len() < 12 || query[2] & 0x80 != 0 {
        return None; // too short, no address yet, or someone else's response
    }
    let questions = u16::from_be_bytes([query[4], query[5]]);
    let mut at = 12;
    for _ in 0..questions {
        let mut ours = true;
        let mut labels = 0;
        loop {
            let len = *query.get(at)? as usize;
            at += 1;
            if len == 0 {
                break;
            }
            if len > 63 {
                return None; // compression pointer or reserved: queries from real stacks do not use them
            }
            let label = query.get(at..at + len)?;
            at += len;
            ours &= match labels {
                0 => label.eq_ignore_ascii_case(host),
                1 => label.eq_ignore_ascii_case(b"local"),
                _ => false,
            };
            labels += 1;
        }
        let qtype = u16::from_be_bytes([*query.get(at)?, *query.get(at + 1)?]);
        let qclass = u16::from_be_bytes([*query.get(at + 2)?, *query.get(at + 3)?]) & 0x7fff;
        at += 4;
        if ours && labels == 2 && (qtype == 1 || qtype == 255) && qclass == 1 {
            return build(host, ip, out);
        }
    }
    None
}

fn build(host: &[u8], ip: [u8; 4], out: &mut [u8]) -> Option<usize> {
    let len = 12 + 1 + host.len() + 1 + 5 + 1 + 10 + 4;
    let out = out.get_mut(..len)?;
    out[..12].copy_from_slice(&[0, 0, 0x84, 0, 0, 0, 0, 1, 0, 0, 0, 0]);
    let mut at = 12;
    out[at] = host.len() as u8;
    out[at + 1..at + 1 + host.len()].copy_from_slice(host);
    at += 1 + host.len();
    out[at] = 5;
    out[at + 1..at + 6].copy_from_slice(b"local");
    at += 6;
    out[at..at + 15].copy_from_slice(&[
        0, 0, 1, 0x80, 1, 0, 0, 0, 120, 0, 4, ip[0], ip[1], ip[2], ip[3],
    ]);
    Some(len)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn question(name: &[&str], qtype: u16, qclass: u16) -> std::vec::Vec<u8> {
        let mut q = std::vec![0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0]; // id 0, flags 0, QDCOUNT 1
        for label in name {
            q.push(label.len() as u8);
            q.extend_from_slice(label.as_bytes());
        }
        q.push(0);
        q.extend_from_slice(&qtype.to_be_bytes());
        q.extend_from_slice(&qclass.to_be_bytes());
        q
    }

    const IP: [u8; 4] = [192, 168, 1, 77];

    #[test]
    fn answers_an_a_question_for_its_own_name() {
        let mut out = [0u8; 128];
        let n = answer(
            &question(&["rovi-car", "local"], 1, 1),
            b"rovi-car",
            IP,
            &mut out,
        )
        .unwrap();
        let r = &out[..n];
        assert_eq!(&r[..12], &[0, 0, 0x84, 0, 0, 0, 0, 1, 0, 0, 0, 0]); // response, authoritative, 1 answer
        assert_eq!(
            &r[12..],
            &[
                8, b'r', b'o', b'v', b'i', b'-', b'c', b'a', b'r', 5, b'l', b'o', b'c', b'a', b'l',
                0, 0, 1, 0x80, 1, 0, 0, 0, 120, 0, 4, 192, 168, 1, 77
            ]
        ); // A, IN + cache-flush, TTL 120, rdlen 4
    }

    #[test]
    fn matches_case_insensitively_and_accepts_the_unicast_response_bit_and_any() {
        let mut out = [0u8; 128];
        assert!(answer(
            &question(&["ROVI-Car", "LOCAL"], 1, 0x8001),
            b"rovi-car",
            IP,
            &mut out
        )
        .is_some());
        assert!(answer(
            &question(&["rovi-car", "local"], 255, 1),
            b"rovi-car",
            IP,
            &mut out
        )
        .is_some());
    }

    #[test]
    fn ignores_other_names_types_and_classes() {
        let mut out = [0u8; 128];
        assert_eq!(
            answer(
                &question(&["other", "local"], 1, 1),
                b"rovi-car",
                IP,
                &mut out
            ),
            None
        );
        assert_eq!(
            answer(
                &question(&["rovi-car", "local"], 28, 1),
                b"rovi-car",
                IP,
                &mut out
            ),
            None
        ); // AAAA
        assert_eq!(
            answer(
                &question(&["rovi-car", "local"], 1, 3),
                b"rovi-car",
                IP,
                &mut out
            ),
            None
        ); // CH
        assert_eq!(
            answer(
                &question(&["rovi-car", "lan"], 1, 1),
                b"rovi-car",
                IP,
                &mut out
            ),
            None
        );
        assert_eq!(
            answer(
                &question(&["x", "rovi-car", "local"], 1, 1),
                b"rovi-car",
                IP,
                &mut out
            ),
            None
        );
    }

    #[test]
    fn ignores_responses_and_unspecified_address() {
        let mut out = [0u8; 128];
        let mut q = question(&["rovi-car", "local"], 1, 1);
        q[2] = 0x84; // QR set: someone else's answer
        assert_eq!(answer(&q, b"rovi-car", IP, &mut out), None);
        assert_eq!(
            answer(
                &question(&["rovi-car", "local"], 1, 1),
                b"rovi-car",
                [0; 4],
                &mut out
            ),
            None
        );
    }

    #[test]
    fn finds_our_question_among_several() {
        let mut q = question(&["_http", "_tcp", "local"], 12, 1);
        q[5] = 2;
        q.extend_from_slice(&question(&["rovi-car", "local"], 1, 1)[12..]);
        let mut out = [0u8; 128];
        assert!(answer(&q, b"rovi-car", IP, &mut out).is_some());
    }

    #[test]
    fn malformed_or_hostile_packets_never_panic() {
        let mut out = [0u8; 128];
        let good = question(&["rovi-car", "local"], 1, 1);
        for cut in 0..good.len() {
            assert_eq!(
                answer(&good[..cut], b"rovi-car", IP, &mut out),
                None,
                "cut {cut}"
            );
        }
        let mut ptr = std::vec![0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0xC0, 12, 0, 1, 0, 1]; // compression loop
        assert_eq!(answer(&ptr, b"rovi-car", IP, &mut out), None);
        ptr[12] = 63; // label longer than the packet
        assert_eq!(answer(&ptr, b"rovi-car", IP, &mut out), None);
        assert_eq!(answer(&good, b"rovi-car", IP, &mut [0u8; 10]), None); // output too small
    }
}
