package org.nprgm.client;

import org.json.*;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import javax.net.ssl.HttpsURLConnection;

/** One tested OpenAI-compatible connection; never follows redirects or logs credentials. */
final class RpgApi {
    static final int CAP=2*1024*1024;
    static String base(String raw)throws IOException {
        try {
            URI u=new URI(raw.trim());
            if(!"https".equalsIgnoreCase(u.getScheme())||u.getHost()==null||u.getRawUserInfo()!=null||u.getRawQuery()!=null||u.getRawFragment()!=null)
                throw new IOException("bad_endpoint");
            String b=raw.trim().replaceAll("/+$","");
            if(b.endsWith("/chat/completions"))b=b.substring(0,b.length()-17);
            if(b.endsWith("/models"))b=b.substring(0,b.length()-7);
            URI v=new URI(b);
            String host=v.getHost().toLowerCase(Locale.ROOT);
            if(v.getPath().isEmpty()){
                if(host.equals("api.openai.com")||host.equals("api.deepseek.com"))b+="/v1";
                else if(host.equals("openrouter.ai"))b+="/api/v1";
            } else if(host.equals("openrouter.ai")&&v.getPath().equals("/api")) b+="/v1";
            return b;
        }catch(URISyntaxException|NullPointerException e){throw new IOException("bad_endpoint");}
    }
    static JSONObject request(String endpoint,String key,JSONObject body)throws Exception {
        HttpsURLConnection c=(HttpsURLConnection)new URL(endpoint).openConnection();
        c.setInstanceFollowRedirects(false);c.setConnectTimeout(20000);c.setReadTimeout(180000);
        c.setRequestProperty("Accept","application/json");
        if(key!=null&&!key.trim().isEmpty())c.setRequestProperty("Authorization","Bearer "+key.trim());
        try {
            if(body!=null){
                c.setRequestMethod("POST");c.setDoOutput(true);c.setRequestProperty("Content-Type","application/json; charset=utf-8");
                byte[] bytes=body.toString().getBytes(StandardCharsets.UTF_8);c.setFixedLengthStreamingMode(bytes.length);
                try(OutputStream o=c.getOutputStream()){o.write(bytes);}
            }else c.setRequestMethod("GET");
            int status=c.getResponseCode();
            if(status<200||status>=300){
                // Keep only a machine-readable provider code, never its raw body.
                String tag="";
                try(InputStream in=c.getErrorStream()){
                    if(in!=null){ByteArrayOutputStream o=new ByteArrayOutputStream();byte[] b=new byte[2048];int n;
                        while((n=in.read(b))!=-1&&o.size()<8192)o.write(b,0,n);
                        JSONObject err=new JSONObject(new String(o.toByteArray(),StandardCharsets.UTF_8)).optJSONObject("error");
                        if(err!=null){String v=err.optString("code","");if(v.matches("[a-zA-Z0-9_-]{1,60}"))tag="_"+v;}
                    }
                }catch(Exception ignored){}
                throw new IOException("http_"+status+tag);
            }
            try(InputStream in=c.getInputStream();ByteArrayOutputStream out=new ByteArrayOutputStream()){
                byte[] buffer=new byte[16384];int n;
                while((n=in.read(buffer))!=-1){if(out.size()+n>CAP)throw new IOException("response_too_large");out.write(buffer,0,n);}
                return new JSONObject(new String(out.toByteArray(),StandardCharsets.UTF_8));
            }
        }finally{c.disconnect();}
    }
    static String[] models(String base,String key)throws Exception {
        JSONArray rows=request(base(base)+"/models",key,null).getJSONArray("data");
        TreeSet<String> ids=new TreeSet<>();
        for(int i=0;i<rows.length()&&i<3000;i++){
            String id=rows.getJSONObject(i).optString("id","");if(!id.isEmpty()&&id.length()<300)ids.add(id);
        }
        if(ids.isEmpty())throw new IOException("empty_models");
        return ids.toArray(new String[0]);
    }
    static String chat(String endpoint,String model,String key,String system,String user,int limit,boolean json)throws Exception{
        if(model.trim().isEmpty())throw new IOException("no_model");
        JSONArray messages=new JSONArray().put(new JSONObject().put("role","system").put("content",system))
            .put(new JSONObject().put("role","user").put("content",user));
        String normalized=base(endpoint);
        String host=new URI(normalized).getHost();
        boolean modernOpenAI="api.openai.com".equals(host)&&(model.startsWith("gpt-5")||model.matches("o[134].*"));
        JSONObject body=new JSONObject().put("model",model.trim()).put("messages",messages)
            .put(modernOpenAI?"max_completion_tokens":"max_tokens",Math.max(256,Math.min(limit,32768))).put("stream",false);
        if(json&&("api.deepseek.com".equals(host)||"api.openai.com".equals(host)))body.put("response_format",new JSONObject().put("type","json_object"));
        // Keep the request minimal for providers with different capabilities.
        // JSON is requested in the instructions; not all endpoints support response_format.
        JSONObject response=request(normalized+"/chat/completions",key,body);
        JSONArray choices=response.optJSONArray("choices");
        if(choices==null||choices.length()==0)throw new IOException("empty_choices");
        JSONObject choice=choices.getJSONObject(0);
        if("length".equals(choice.optString("finish_reason")))throw new IOException("truncated_output_"+limit);
        JSONObject msg=choice.optJSONObject("message");if(msg==null)throw new IOException("empty_message");
        Object content=msg.opt("content");String result="";
        if(content instanceof String)result=(String)content;
        else if(content instanceof JSONArray){
            StringBuilder sb=new StringBuilder();JSONArray a=(JSONArray)content;
            for(int i=0;i<a.length();i++){JSONObject p=a.optJSONObject(i);if(p!=null)sb.append(p.optString("text",""));}
            result=sb.toString();
        }
        if(result.trim().isEmpty())throw new IOException("empty_content");
        return MainActivity.sanitizeReply(result);
    }
    static String reason(Throwable e){
        String m=e.getMessage()==null?"":e.getMessage();
        if(e instanceof java.net.SocketTimeoutException)return "Сервер не ответил вовремя. Повтори попытку; ход и кости сохранены.";
        if(e instanceof java.net.UnknownHostException)return "Адрес сервера не найден. Проверь URL и интернет.";
        if(e instanceof javax.net.ssl.SSLException)return "Ошибка защищённого соединения HTTPS.";
        if(m.contains("http_401"))return "401: сервер отклонил API-ключ.";
        if(m.contains("http_403"))return "403: нет разрешения на выбранную модель или API.";
        if(m.contains("http_404"))return "404: неверный адрес API или идентификатор модели.";
        if(m.contains("http_402"))return "402: проверь баланс или доступ к выбранной модели.";
        if(m.contains("http_429"))return "429: лимит запросов или исчерпана квота.";
        if(m.contains("context_length")||m.contains("context_window"))return "Контекст запроса превышает окно модели. Нужна модель с большим контекстом или меньший объём данных.";
        if(m.contains("http_400"))return "400: сервер отклонил запрос. Проверь идентификатор модели и допустимый предел токенов в настройках ведущего.";
        if(m.matches(".*http_5\\d\\d.*"))return "Сервис ведущего временно недоступен ("+m+").";
        if(m.contains("bad_endpoint"))return "Укажи корректный HTTPS-адрес API без параметров.";
        if(m.contains("no_model"))return "Выбери модель.";
        if(m.contains("truncated_output"))return "Модель достигла предела ответа. Увеличь бюджет генерации в разделе «Ведущий» (если модель его поддерживает) или заполняй поля небольшими группами. Сохранённые данные не изменены.";
        if(m.contains("empty_content"))return "Сервер ответил, но модель не вернула текст.";
        if(m.contains("empty_models"))return "Список моделей пуст. Введи точное имя модели вручную.";
        return "Операция не выполнена: "+e.getClass().getSimpleName()+(m.matches("[a-z_0-9]{1,60}")?" ("+m+")":"");
    }
}
