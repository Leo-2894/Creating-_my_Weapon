package com.tcomuse.speech;

import com.tcomuse.chat.ProfanityFilter;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.util.Base64;

/** 팀 백엔드의 견주는 코드를 그대로 부른다. 한 줄에 "앞줄 이번줄"(base64)을 받아 "방송을 끝내는 말, 채팅에서 막는 말"을 돌려준다. */
class Match {

    public static void main(String[] args) throws Exception {
        SpeechProfanity speech = new SpeechProfanity();
        ProfanityFilter chat = new ProfanityFilter("chat/profanity.yml");
        Method matches = ProfanityFilter.class.getDeclaredMethod("matches", String.class);
        matches.setAccessible(true);
        System.out.println("ready");
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in));
        for (String line; (line = in.readLine()) != null; ) {
            String[] said = line.split(" ", 2);
            String text = decode(said[1]);
            String word = speech.find(decode(said[0]), text).orElse("");
            System.out.println(encode(word) + " " + encode(blocked(chat, matches, text)));
        }
    }

    /** 채팅의 판정은 걸렸는지만 알려 준다. 어디인지는 줄에서 걸리는 가장 짧은 토막으로 보여 준다. */
    private static String blocked(ProfanityFilter chat, Method matches, String text)
            throws ReflectiveOperationException {
        if (!(boolean) matches.invoke(chat, text)) {
            return "";
        }
        String[] words = text.strip().split("\\s+");
        for (int size = 1; size < words.length; size++) {
            for (int i = 0; i + size <= words.length; i++) {
                String part = String.join(" ", java.util.Arrays.copyOfRange(words, i, i + size));
                if ((boolean) matches.invoke(chat, part)) {
                    return part;
                }
            }
        }
        return text;
    }

    private static String decode(String text) {
        return new String(Base64.getDecoder().decode(text), StandardCharsets.UTF_8);
    }

    private static String encode(String text) {
        return Base64.getEncoder().encodeToString(text.getBytes(StandardCharsets.UTF_8));
    }
}
