package org.nprgm.client;

import android.app.*;
import android.content.*;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.*;
import android.text.InputType;
import android.view.*;
import android.widget.*;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import org.json.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;
import java.util.function.Consumer;

/** New independent RPG launcher. Old NPR tools remain available as optional import/catalog. */
public final class RpgActivity extends Activity {
    static final int BG=0xff12151b,SURFACE=0xff202630,LINE=0xff333c4b,TEXT=0xfff1eee8,MUTED=0xffaeb9c9,ACCENT=0xffd9b786,DARK=0xff1d1811;
    static final int EXPORT=501,IMPORT=502;
    final ExecutorService worker=Executors.newSingleThreadExecutor();
    LinearLayout shell,body,header,footer;
    ScrollView scroll;
    TextView notice;
    ProgressBar progress;
    final ArrayList<View> buttons=new ArrayList<>();
    File root;
    SharedPreferences profile;
    boolean busy=false,destroyed=false,backFromCatalog=false;
    int page=0,step=0;
    String active="",exportId="",draftText="",draftKind="play";
    JSONObject current,wizard;
    EditText composer;
    ArrayList<EditText[]> statRows,skillRows,resourceRows;
    TextView statBudgetLabel,skillBudgetLabel;
    @Override public void onCreate(Bundle saved){
        super.onCreate(saved);getWindow().setStatusBarColor(BG);getWindow().setNavigationBarColor(BG);
        getWindow().setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
        root=new File(getNoBackupFilesDir(),"rpg-v3");root.mkdirs();
        profile=getSharedPreferences("rpg-v3-gm",MODE_PRIVATE);
        library();
    }
    int dp(float v){return (int)(v*getResources().getDisplayMetrics().density+.5f);}
    GradientDrawable bg(int color,int radius,int border){GradientDrawable d=new GradientDrawable();d.setColor(color);d.setCornerRadius(dp(radius));if(border!=0)d.setStroke(dp(1),border);return d;}
    LinearLayout col(){LinearLayout l=new LinearLayout(this);l.setOrientation(LinearLayout.VERTICAL);return l;}
    LinearLayout row(){LinearLayout l=new LinearLayout(this);l.setOrientation(LinearLayout.HORIZONTAL);l.setGravity(Gravity.CENTER_VERTICAL);return l;}
    void gap(LinearLayout into,int h){View v=new View(this);into.addView(v,new LinearLayout.LayoutParams(1,dp(h)));}
    TextView label(LinearLayout into,String s,int size,int color,boolean bold){
        TextView t=new TextView(this);t.setText(s);t.setTextColor(color);t.setTextSize(size);t.setLineSpacing(dp(2),1.08f);
        if(bold)t.setTypeface(Typeface.DEFAULT,Typeface.BOLD);into.addView(t,new LinearLayout.LayoutParams(-1,-2));return t;
    }
    Button btn(LinearLayout into,String s,boolean primary,Runnable action){return btn(into,s,primary,action,new LinearLayout.LayoutParams(-1,dp(52)));}
    Button btn(LinearLayout into,String s,boolean primary,Runnable action,LinearLayout.LayoutParams params){
        Button b=new Button(this);b.setText(s);b.setTextSize(15);b.setAllCaps(false);b.setTextColor(primary?DARK:TEXT);
        b.setBackground(bg(primary?ACCENT:SURFACE,12,primary?0:LINE));b.setPadding(dp(10),0,dp(10),0);
        params.topMargin=dp(7);params.bottomMargin=dp(3);if(params.width==0)params.rightMargin=dp(6);
        into.addView(b,params);buttons.add(b);b.setEnabled(!busy);b.setOnClickListener(v->{if(!busy)action.run();});return b;
    }
    EditText field(LinearLayout into,String title,String hint,String value,int lines){
        if(!title.isEmpty()){gap(into,11);label(into,title,14,MUTED,true);}
        EditText e=new EditText(this);e.setText(value);e.setHint(hint);e.setTextSize(16);e.setTextColor(TEXT);e.setHintTextColor(MUTED);
        e.setPadding(dp(12),dp(10),dp(12),dp(10));e.setBackground(bg(BG,10,LINE));
        if(lines==1)e.setSingleLine(true);else{e.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_FLAG_MULTI_LINE|InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);e.setMinLines(lines);e.setGravity(Gravity.TOP);}
        LinearLayout.LayoutParams p=new LinearLayout.LayoutParams(-1,-2);p.topMargin=dp(5);p.bottomMargin=dp(5);into.addView(e,p);return e;
    }
    LinearLayout card(LinearLayout into){LinearLayout c=col();c.setBackground(bg(SURFACE,16,LINE));c.setPadding(dp(16),dp(14),dp(16),dp(14));LinearLayout.LayoutParams p=new LinearLayout.LayoutParams(-1,-2);p.bottomMargin=dp(12);into.addView(c,p);return c;}
    String val(EditText e){return e.getText().toString().trim();}
    JSONObject j(Object... kv){try{JSONObject o=new JSONObject();for(int i=0;i<kv.length;i+=2)o.put((String)kv[i],kv[i+1]);return o;}catch(JSONException e){throw new IllegalArgumentException(e);}}
    String s(JSONObject o,String k){return o.optString(k,"");}
    void frame(int p,String title,String sub,boolean nav){
        page=p;composer=null;buttons.clear();if(p==1)getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_SECURE);shell=col();shell.setBackgroundColor(BG);
        shell.setPadding(dp(18),dp(12),dp(18),dp(8));
        if(Build.VERSION.SDK_INT>=35)shell.setOnApplyWindowInsetsListener((v,i)->{
            android.graphics.Insets a=i.getInsets(WindowInsets.Type.systemBars()|WindowInsets.Type.displayCutout()|WindowInsets.Type.ime());
            v.setPadding(dp(18)+a.left,dp(12)+a.top,dp(18)+a.right,dp(8)+a.bottom);return i;});
        header=col();shell.addView(header);
        label(header,"N P R   /   R P G",11,ACCENT,true);
        gap(header,6);label(header,title,27,TEXT,true);
        if(!sub.isEmpty())label(header,sub,14,MUTED,false);gap(header,10);
        progress=new ProgressBar(this,null,android.R.attr.progressBarStyleHorizontal);progress.setIndeterminate(true);
        progress.setIndeterminateTintList(ColorStateList.valueOf(ACCENT));progress.setVisibility(busy?View.VISIBLE:View.GONE);shell.addView(progress,new LinearLayout.LayoutParams(-1,dp(3)));
        notice=label(shell,"",13,MUTED,false);notice.setVisibility(View.GONE);
        scroll=new ScrollView(this);scroll.setFillViewport(false);body=col();scroll.addView(body);shell.addView(scroll,new LinearLayout.LayoutParams(-1,0,1));
        footer=col();shell.addView(footer);
        if(nav){
            LinearLayout n=row();footer.addView(n);
            btn(n,"Кампании",p==0,this::library,new LinearLayout.LayoutParams(0,dp(48),1));
            btn(n,"Ведущий",p==1,this::connection,new LinearLayout.LayoutParams(0,dp(48),1));
            btn(n,"Импорт",p==2,this::tools,new LinearLayout.LayoutParams(0,dp(48),1));
        }
        setContentView(shell);
    }
    void note(String msg,boolean error){if(destroyed)return;notice.setVisibility(View.VISIBLE);notice.setTextColor(error?0xffffaa9b:ACCENT);notice.setText(msg);}
    void lock(boolean value){busy=value;for(View b:buttons)b.setEnabled(!value);if(progress!=null)progress.setVisibility(value?View.VISIBLE:View.GONE);}
    interface Job<T>{T run()throws Exception;}
    <T> void task(String message,Job<T> job,Consumer<T> onDone){
        if(busy)return;lock(true);note(message,false);
        worker.execute(()->{
            try{T r=job.run();runOnUiThread(()->{if(destroyed)return;lock(false);notice.setVisibility(View.GONE);onDone.accept(r);});}
            catch(Throwable e){String m=error(e);runOnUiThread(()->{if(destroyed)return;lock(false);note(m,true);});}
        });
    }
    int creationLimit(String field){
        switch(field){
            case "title":case "name":return 100;
            case "genre":return 120;
            case "location":return 240;
            case "world":return 16000;
            case "rules":return 12000;
            case "initial":return 8000;
            case "bio":return 10000;
            default:return field.startsWith("world_details.")?3000:2000;
        }
    }
    String creationLabel(String k){
        switch(k){
            case "title":return "Название кампании";
            case "name":return "Имя героя";
            case "genre":return "Жанр";
            case "location":return "Начальное место";
            case "world":return "Главная идея мира";
            case "rules":return "Правила кампании";
            case "initial":return "Начальная ситуация";
            case "bio":return "История героя";
        }
        for(int i=0;i<WORLD_KEYS.length;i++)if(k.equals("world_"+WORLD_KEYS[i]))return WORLD_LABELS[i];
        for(int i=0;i<HERO_KEYS.length;i++)if(k.equals("hero_"+HERO_KEYS[i]))return HERO_LABELS[i];
        return "Текстовое поле";
    }
    void checkField(String key,EditText field)throws IOException{
        int max=creationLimit(key);String v=val(field);
        if(v.codePointCount(0,v.length())>max||v.indexOf(0)>=0||
            ((key.equals("title")||key.equals("name"))&&v.isEmpty())){
            field.setError("Проверь заполнение: максимум "+max+" символов.");
            field.requestFocus();
            String code=key.startsWith("world_details.")?"world_"+key.substring(14):
                key.startsWith("details.")?"hero_"+key.substring(8):key;
            throw new IOException("creation_text:"+code+":"+max);
        }
    }
    SharedPreferences wizardDraft(){return getSharedPreferences("rpg-v3-wizard",MODE_PRIVATE);}
    void rememberWizard(int stage){wizardDraft().edit().putString("data",wizard.toString()).putInt("stage",stage).apply();}
    void resumeWizard(){
        try{
            wizard=new JSONObject(wizardDraft().getString("data",""));
            int stage=wizardDraft().getInt("stage",1);
            if(stage==3)wizardMechanics();else if(stage==2)wizardHero();else wizardWorld();
        }catch(Exception e){note("Черновик недоступен. Можно начать новую кампанию.",true);}
    }
    String error(Throwable e){
        String m=e.getMessage()==null?"":e.getMessage();
        if(m.contains("creation_text:")){
            String[] parts=m.substring(m.indexOf("creation_text:")).split(":");
            if(parts.length>=3&&parts[2].matches("[0-9]+"))return "Поле «"+creationLabel(parts[1])+"»: максимум "+parts[2]+" символов. Проверь заполнение.";
        }
        if(m.contains("creation_stats:"))return "Недопустимая характеристика или её название. Проверь предел выбранного масштаба.";
        if(m.contains("creation_skills:"))return "Недопустимый навык или его название. Проверь предел выбранного масштаба.";
        if(m.contains("creation_resources:"))return "Ресурс: текущее значение должно быть от нуля до максимума; максимум ограничен масштабом героя.";
        if(m.contains("creation_inventory"))return "Инвентарь: не более 100 предметов, название каждого — до 240 символов.";
        if(m.contains("storage_error:"))return "Не удалось записать кампанию на устройство. Проверь свободное место. Код: "+m.replace("engine:","");
        if(m.contains("engine_data_shape"))return "Ошибка структуры данных кампании (engine_data_shape). Черновик сохранён.";
        if(m.startsWith("engine:")&&!m.contains("story_")&&!m.contains("budget")&&!m.contains("build_count")&&!m.contains("pending_")&&!m.contains("resolved_checks")&&!m.contains("unknown_stat")&&!m.contains("unknown_skill")&&!m.contains("delta_")&&!m.contains("check_")&&!m.contains("number_out_of_range")&&!m.contains("unknown_resource")&&!m.contains("scene_schema")&&!m.contains("item_missing"))return "Движок отклонил операцию. Код: "+m.substring(7);
        if(m.contains("resolved_checks_cannot_discard"))return "Кости уже выпали. Повтори отправку: результат сохранён, повторного броска не будет.";
        if(m.contains("pending_other_action"))return "Есть незавершённый ход. Верни его текст или отмени заявку до броска.";
        if(m.contains("story_"))return "Мастер вернул неполный сюжетный план или не пересмотрел наступившую сюжетную линию. Повтори ход: состояние и броски сохранены.";
        if(m.contains("stat_budget")||m.contains("skill_budget")||m.contains("build_count"))return "Превышен бюджет очков или число характеристик. Измени лист персонажа.";
        if(m.contains("unknown_stat")||m.contains("unknown_skill")||m.contains("delta_")||m.contains("check_")||m.contains("number_out_of_range")||m.contains("unknown_resource")||m.contains("scene_schema")||m.contains("JSONDecodeError")||m.contains("item_missing"))return "Ведущий вернул некорректную механику. Ход не изменён. Повтори с сохранёнными бросками.";
        return RpgApi.reason(e);
    }
    String py(String op,JSONObject data)throws Exception{
        synchronized(RpgActivity.class){if(!Python.isStarted())Python.start(new AndroidPlatform(getApplicationContext()));}
        JSONObject response=new JSONObject(Python.getInstance().getModule("rpg_core").callAttr("dispatch_safe",root.getAbsolutePath(),op,data.toString()).toString());
        if(!response.optBoolean("ok"))throw new IOException("engine:"+response.optString("code","unknown"));
        return response.get("value").toString();
    }
    JSONObject result(String op,JSONObject data)throws Exception{return new JSONObject(py(op,data));}
    void library(){
        active="";current=null;draftText="";frame(0,"Твои кампании","Новая история начинается здесь.",true);
        btn(body,"＋  Новая кампания",true,this::startWizard);if(wizardDraft().contains("data"))btn(body,"Продолжить создание кампании",false,this::resumeWizard);gap(body,8);
        label(body,ready()?"Ведущий: "+profile.getString("label","подключён"):"Ведущий не настроен — можно создать кампанию без него.",13,MUTED,false);gap(body,12);
        final LinearLayout list=col();body.addView(list);
        task("Загрузка локальной библиотеки…",()->new JSONArray(py("list",j())),a->{
            if(a.length()==0){LinearLayout c=card(list);label(c,"Пока нет кампаний",20,TEXT,true);gap(c,5);label(c,"Создай собственный мир и героя. Для создания не нужны модель, API или GitHub.",15,MUTED,false);}
            for(int i=0;i<a.length();i++){JSONObject x=a.optJSONObject(i);if(x==null)continue;String id=s(x,"id");
                LinearLayout c=card(list);label(c,s(x,"title"),21,TEXT,true);label(c,s(x,"hero")+"  ·  "+x.optInt("turns")+" ходов",14,MUTED,false);
                if(!s(x,"genre").isEmpty())label(c,s(x,"genre"),13,ACCENT,false);
                btn(c,"Продолжить",true,()->openGame(id));}
        });
    }
    void startWizard(){
        wizard=j("title","","genre","Фэнтези","world","","initial","","location","","preset","novice","story_mode","guided","world_details",j(),"rules",
            "Универсальная система: d20 + характеристика + навык + обстоятельства ≥ сложность. Обычная сложность 10–15. Бросок только при неопределённости. Игрок управляет намерениями героя. Мастер отвечает за мир.",
            "hero",j("name","","bio","","details",j(),"stats",j("Сила",0,"Ловкость",0,"Восприятие",0,"Интеллект",0,"Воля",0,"Обаяние",0),"skills",j(),"resources",j("Здоровье",j("value",20,"max",20)),"inventory",new JSONArray()));
        rememberWizard(1);wizardWorld();
    }
    void wizardTop(String title,String sub,int n){
        step=n;frame(3,title,sub,false);
        label(header,"ШАГ "+n+" ИЗ 3",12,ACCENT,true);
    }
    String[] WORLD_KEYS={"era","places","society","magic","tension","tone"};
    String[] WORLD_LABELS={"Эпоха и технологии","География и важные места","Общество и фракции","Законы мира, магия и необычное","Центральное противоречие мира","Тон и литературные ориентиры"};
    String[] WORLD_HINTS={"Средневековье, современность, далёкое будущее…","Города, государства, путь героя…","Кто обладает властью? Какие группы в конфликте?","Что возможно и что невозможно?","Какое изменение нарушает привычный порядок?","Психологическая драма, мистика, приключение…"};
    String[] HERO_KEYS={"age","origin","occupation","appearance","personality","motivation","relationships","abilities"};
    String[] HERO_LABELS={"Возраст и жизненный этап","Происхождение","Занятие и социальная роль","Внешность и физическое состояние","Характер и мировоззрение","Цели, потребности и противоречия","Связи, близкие, соперники","Способности, ограничения и уязвимости"};
    String[] HERO_HINTS={"Возраст, зрелость, жизненный опыт…","Семья, родина, культура…","Профессия, статус, обучение…","Телосложение, особенности, здоровье…","Привычки, убеждения, отношение к миру…","Чего хочет герой? Что его сдерживает?","Значимые люди и история отношений…","Что умеет герой и чего не умеет?"};
    JSONObject collect(String[] keys,EditText[] fields){JSONObject o=j();try{for(int i=0;i<keys.length;i++)o.put(keys[i],val(fields[i]));}catch(Exception e){throw new IllegalArgumentException(e);}return o;}
    void fillBlank(EditText e,String proposed){if(val(e).isEmpty()&&!proposed.isEmpty())e.setText(proposed);}
    JSONObject proposed(String raw)throws Exception{
        raw=raw.trim();String f=new String(new char[]{96,96,96});if(raw.startsWith(f)){int n=raw.indexOf('\n');if(n>=0)raw=raw.substring(n+1);if(raw.endsWith(f))raw=raw.substring(0,raw.length()-3);}
        return new JSONObject(raw);
    }
    // Each batch requests only missing fields; earlier successful batches remain usable
    // even if the provider refuses or truncates a later request.
    JSONObject suggestInBatches(JSONObject idea,String detailKey,String[] primary,String[] detail,String role)throws Exception{
        JSONObject working=new JSONObject(idea.toString());
        JSONObject nested=working.optJSONObject(detailKey);
        if(nested==null){nested=j();working.put(detailKey,nested);}
        JSONObject patch=j(),detailPatch=j();patch.put(detailKey,detailPatch);
        ArrayList<String> missing=new ArrayList<>();
        for(String k:primary)if(s(working,k).isEmpty())missing.add(k);
        for(String k:detail)if(s(nested,k).isEmpty())missing.add(detailKey+"."+k);
        int completed=0;String problem="";
        for(int i=0;i<missing.size();i+=3){
            List<String> group=missing.subList(i,Math.min(i+3,missing.size()));
            JSONObject constraints=j();for(String k:group)constraints.put(k,Math.min(creationLimit(k),500));
            JSONObject input=j("known",working,"requested_fields",new JSONArray(group),"max_chars_by_field",constraints);
            String sys=role+" Заполни ТОЛЬКО запрошенные поля. Верни плоский JSON, ключи точно как в requested_fields, включая точки. "
                +"Соблюдай max_chars_by_field. Название и имя — только название и имя, без описания. Остальные поля — содержательные русские строки. "
                +"Не повторяй известные данные и не добавляй других ключей. Согласуй предложения с уже заданными сведениями.";
            try{
                JSONObject p=proposed(ask(j("system",sys,"user",input.toString()),1800));
                for(String k:group){
                    Object raw=p.opt(k);
                    if(!(raw instanceof String))throw new IOException("missing_suggestion");
                    String v=((String)raw).trim();
                    if(v.isEmpty()||v.codePointCount(0,v.length())>constraints.getInt(k))throw new IOException("invalid_suggestion_length:"+k.replace(".","_"));
                }
                for(String k:group){
                    String v=p.getString(k).trim();
                    if(k.startsWith(detailKey+".")){String d=k.substring(detailKey.length()+1);nested.put(d,v);detailPatch.put(d,v);}
                    else{working.put(k,v);patch.put(k,v);}
                    completed++;
                }
            }catch(Exception e){problem=error(e);break;}
        }
        patch.put("_completed",completed).put("_remaining",missing.size()-completed).put("_problem",problem);
        return patch;
    }
    void chooseOutputBudget(){
        if(!"api".equals(profile.getString("mode",""))){note("Настройка относится к API-ведущему. Локальная GGUF-модель использует собственные ограничения.",true);return;}
        int[] limits={2048,4096,8192,16384,32768};
        String[] names={"2 048","4 096","8 192","16 384","32 768"};
        int selected=2;for(int i=0;i<limits.length;i++)if(limits[i]==profile.getInt("output_budget",8192))selected=i;
        new AlertDialog.Builder(this).setTitle("Предел ответа в токенах")
            .setSingleChoiceItems(names,selected,(d,i)->{profile.edit().putInt("output_budget",limits[i]).apply();d.dismiss();
                note("Бюджет ответа: "+limits[i]+" токенов. Повторный запуск заполнит только пустые поля.",false);})
            .setNegativeButton("Отмена",null).show();
    }
    void suggestionNotice(JSONObject p){
        int n=p.optInt("_completed"),left=p.optInt("_remaining");
        if(left==0)note(n==0?"Все поля уже заполнены.":"Заполнено полей: "+n+". Проверь и отредактируй предложения.",false);
        else note("Заполнено: "+n+". Осталось: "+left+". "+s(p,"_problem")+" Повторный запуск запросит только пустые поля.",true);
    }
    void wizardWorld(){
        wizardTop("Создай свой мир","Мастер может дополнить твою идею. Все поля доступны для редактирования.",1);
        LinearLayout c=card(body);
        EditText name=field(c,"Название кампании","Например, Город под дождём",s(wizard,"title"),1);
        EditText genre=field(c,"Жанр","Фэнтези, хоррор, фантастика…",s(wizard,"genre"),1);
        EditText world=field(c,"Главная идея мира","О чём эта история? Как устроен мир?",s(wizard,"world"),4);
        EditText place=field(c,"Начальное место","Где находится герой?",s(wizard,"location"),1);
        EditText start=field(c,"Начальная ситуация","Что происходило до начала игры?",s(wizard,"initial"),3);
        JSONObject details=wizard.optJSONObject("world_details");if(details==null)details=j();
        LinearLayout extra=card(body);label(extra,"Устройство мира",20,TEXT,true);
        EditText[] ws=new EditText[WORLD_KEYS.length];for(int i=0;i<ws.length;i++)ws[i]=field(extra,WORLD_LABELS[i],WORLD_HINTS[i],s(details,WORLD_KEYS[i]),2);
        btn(c,"Дополнить мир с помощью мастера",false,()->{
            if(!ready()){note("Сначала подключи ведущего в разделе «Ведущий». Можно заполнить мир самостоятельно.",true);return;}
            if(val(world).isEmpty()&&val(name).isEmpty()){note("Введи хотя бы идею мира или название.",true);return;}
            JSONObject idea=j("title",val(name),"genre",val(genre),"world",val(world),"location",val(place),"initial",val(start),"world_details",collect(WORLD_KEYS,ws));
            task("Мастер разрабатывает мир по частям…",()->suggestInBatches(idea,"world_details",new String[]{"title","world","location","initial"},WORLD_KEYS,"Ты создаёшь устройство мира литературной RPG. Развивай идею игрока без спойлеров и противоречий."),p->{
                fillBlank(name,s(p,"title"));fillBlank(world,s(p,"world"));fillBlank(place,s(p,"location"));fillBlank(start,s(p,"initial"));JSONObject d=p.optJSONObject("world_details");
                if(d!=null)for(int i=0;i<ws.length;i++)fillBlank(ws[i],s(d,WORLD_KEYS[i]));
                suggestionNotice(p);
            });
        });
        btn(c,"Настроить бюджет ответа",false,this::chooseOutputBudget);
        btn(footer,"Далее · персонаж",true,()->{
            if(val(name).isEmpty()){note("Укажи название кампании.",true);return;}
            try{
                wizard.put("title",val(name)).put("genre",val(genre)).put("world",val(world)).put("location",val(place)).put("initial",val(start)).put("world_details",collect(WORLD_KEYS,ws));rememberWizard(1);
                checkField("title",name);checkField("genre",genre);checkField("world",world);checkField("location",place);checkField("initial",start);
                for(int i=0;i<ws.length;i++)checkField("world_details."+WORLD_KEYS[i],ws[i]);
                rememberWizard(2);wizardHero();}
            catch(Exception e){note(error(e),true);}
        });
        btn(footer,"Отмена",false,this::library);
    }
    void wizardHero(){
        wizardTop("Создай персонажа","Определи личность, историю, связи и границы возможностей героя.",2);
        JSONObject h=wizard.optJSONObject("hero");
        LinearLayout c=card(body);
        EditText name=field(c,"Имя","Имя героя",s(h,"name"),1);
        EditText bio=field(c,"История героя","Переломные события, опыт, предыстория…",s(h,"bio"),4);
        JSONObject details=h.optJSONObject("details");if(details==null)details=j();
        LinearLayout extra=card(body);label(extra,"Личность и отношения",20,TEXT,true);
        EditText[] hs=new EditText[HERO_KEYS.length];for(int i=0;i<hs.length;i++)hs[i]=field(extra,HERO_LABELS[i],HERO_HINTS[i],s(details,HERO_KEYS[i]),2);
        btn(c,"Предложить детали персонажа",false,()->{
            if(!ready()){note("Для предложений подключи ведущего заранее.",true);return;}
            JSONObject idea=j("world",s(wizard,"world"),"genre",s(wizard,"genre"),"world_details",wizard.optJSONObject("world_details"),"name",val(name),"bio",val(bio),"details",collect(HERO_KEYS,hs));
            task("Мастер создаёт героя по частям…",()->suggestInBatches(idea,"details",new String[]{"name","bio"},HERO_KEYS,"Ты разрабатываешь психологически достоверного персонажа. Не меняй заданные игроком факты."),p->{
                fillBlank(name,s(p,"name"));fillBlank(bio,s(p,"bio"));JSONObject d=p.optJSONObject("details");if(d!=null)for(int i=0;i<hs.length;i++)fillBlank(hs[i],s(d,HERO_KEYS[i]));
                suggestionNotice(p);
            });
        });
        btn(c,"Настроить бюджет ответа",false,this::chooseOutputBudget);
        Runnable save=()->{try{h.put("name",val(name)).put("bio",val(bio)).put("details",collect(HERO_KEYS,hs));}catch(Exception e){throw new IllegalArgumentException(e);}};
        btn(footer,"Далее · механика",true,()->{
            if(val(name).isEmpty()){note("Укажи имя героя.",true);return;}
            try{save.run();rememberWizard(2);checkField("name",name);checkField("bio",bio);for(int i=0;i<hs.length;i++)checkField("details."+HERO_KEYS[i],hs[i]);rememberWizard(3);wizardMechanics();}catch(Exception e){note(error(e),true);}
        });
        btn(footer,"Назад",false,()->{save.run();rememberWizard(1);wizardWorld();});
    }
    String preset(){return wizard==null?"novice":wizard.optString("preset","novice");}
    int statMax(){return preset().equals("legendary")?8:preset().equals("experienced")?5:3;}
    int statLimit(){return preset().equals("legendary")?25:preset().equals("experienced")?15:8;}
    int skillMax(){return preset().equals("legendary")?6:preset().equals("experienced")?4:2;}
    int skillLimit(){return preset().equals("legendary")?20:preset().equals("experienced")?12:6;}
    int resourceMax(){return preset().equals("legendary")?1000:preset().equals("experienced")?300:100;}
    int amount(EditText e){try{return Integer.parseInt(val(e));}catch(Exception x){return 0;}}
    int spent(ArrayList<EditText[]> rows){int n=0;if(rows!=null)for(EditText[] f:rows)n+=amount(f[1]);return n;}
    void budgets(){
        if(statBudgetLabel!=null)statBudgetLabel.setText("Очки: "+spent(statRows)+" / "+statLimit()+"  ·  максимум "+statMax()+" на характеристику");
        if(skillBudgetLabel!=null)skillBudgetLabel.setText("Очки: "+spent(skillRows)+" / "+skillLimit()+"  ·  максимум "+skillMax()+" на навык");
    }
    void boundedNumber(EditText e,java.util.function.IntSupplier max){
        e.setFilters(new android.text.InputFilter[]{(src,start,end,dst,dstart,dend)->{
            String next=dst.subSequence(0,dstart).toString()+src.subSequence(start,end)+dst.subSequence(dend,dst.length());
            if(next.isEmpty())return null;
            try{int v=Integer.parseInt(next);return v>=0&&v<=max.getAsInt()?null:"";}catch(Exception x){return "";}
        }});
    }
    void numberRows(LinearLayout parent,JSONObject values,boolean resource,ArrayList<EditText[]> result){
        Iterator<String> keys=values.keys();while(keys.hasNext()){String k=keys.next();if(resource){JSONObject r=values.optJSONObject(k);addNumberRow(parent,result,k,r.optString("value"),r.optString("max"),true);}else addNumberRow(parent,result,k,values.optString(k),"",false);}
        btn(parent,resource?"＋ Ресурс":"＋ Добавить",false,()->{int max=resource?12:result==statRows?12:24;if(result.size()>=max){note("Достигнут предел строк для выбранной механики.",true);return;}addNumberRow(parent,result,"","0",resource?"10":"",resource);budgets();});
    }
    void addNumberRow(LinearLayout parent,ArrayList<EditText[]> list,String name,String value,String max,boolean resource){
        LinearLayout r=row();parent.addView(r,Math.max(0,parent.getChildCount()-(parent.getChildCount()>0&&parent.getChildAt(parent.getChildCount()-1) instanceof Button?1:0)));
        EditText a=new EditText(this),b=new EditText(this);a.setHint("Название");a.setText(name);b.setHint(resource?"Сейчас":"Мод.");b.setText(value);
        a.setSingleLine(true);b.setSingleLine(true);b.setInputType(InputType.TYPE_CLASS_NUMBER);
        for(EditText e:new EditText[]{a,b}){e.setTextColor(TEXT);e.setHintTextColor(MUTED);e.setTextSize(15);e.setBackground(bg(BG,8,LINE));e.setPadding(dp(8),dp(10),dp(8),dp(10));}
        r.addView(a,new LinearLayout.LayoutParams(0,dp(48),3));
        if(!resource){
            b.setKeyListener(null);b.setGravity(Gravity.CENTER);b.setFocusable(false);
            Button minus=new Button(this);minus.setText("−");minus.setMinWidth(0);minus.setPadding(0,0,0,0);r.addView(minus,new LinearLayout.LayoutParams(dp(40),dp(48)));
            r.addView(b,new LinearLayout.LayoutParams(dp(44),dp(48)));
            Button plus=new Button(this);plus.setText("+");plus.setMinWidth(0);plus.setPadding(0,0,0,0);r.addView(plus,new LinearLayout.LayoutParams(dp(40),dp(48)));
            minus.setOnClickListener(v->{if(amount(b)>0)b.setText(""+(amount(b)-1));budgets();});
            plus.setOnClickListener(v->{int cap=list==statRows?statMax():skillMax(),budget=list==statRows?statLimit():skillLimit();
                if(amount(b)>=cap||spent(list)>=budget){note("Больше очков для этой характеристики или набора нет.",true);return;}
                b.setText(""+(amount(b)+1));budgets();});
        }else{boundedNumber(b,this::resourceMax);r.addView(b,new LinearLayout.LayoutParams(0,dp(48),1.4f));}
        EditText m=null;
        if(resource){m=new EditText(this);m.setText(max);m.setHint("Макс.");m.setTextColor(TEXT);m.setHintTextColor(MUTED);m.setTextSize(15);m.setSingleLine(true);m.setInputType(InputType.TYPE_CLASS_NUMBER);boundedNumber(m,this::resourceMax);m.setBackground(bg(BG,8,LINE));m.setPadding(dp(8),dp(10),dp(8),dp(10));r.addView(m,new LinearLayout.LayoutParams(0,dp(48),1.4f));}
        final EditText[] fields=resource?new EditText[]{a,b,m}:new EditText[]{a,b};list.add(fields);
        TextView remove=new TextView(this);remove.setText(" × ");remove.setTextSize(24);remove.setTextColor(ACCENT);remove.setGravity(Gravity.CENTER);r.addView(remove,new LinearLayout.LayoutParams(dp(42),dp(48)));remove.setOnClickListener(v->{list.remove(fields);parent.removeView(r);budgets();});gap(parent,4);
    }
    JSONObject readRows(ArrayList<EditText[]> rows,boolean resource)throws Exception{
        JSONObject o=new JSONObject();for(EditText[] f:rows){String key=val(f[0]);if(key.isEmpty())throw new IOException("empty_name");if(o.has(key))throw new IOException("duplicate_name");int value=Integer.parseInt(val(f[1]));
            if(resource){int max=Integer.parseInt(val(f[2]));if(value<0||max<1||value>max||max>resourceMax())throw new IOException("resource_range");o.put(key,j("value",value,"max",max));}else{if(value<0||value>(rows==statRows?statMax():skillMax()))throw new IOException("modifier_range");o.put(key,value);}
        }if(!resource&&(spent(rows)>(rows==statRows?statLimit():skillLimit())||(rows==statRows&&rows.isEmpty())))throw new IOException("point_budget");return o;
    }
    void wizardMechanics(){
        wizardTop("Лист и правила","Распредели ограниченные очки. Мастер применяет их при проверках.",3);
        statBudgetLabel=null;skillBudgetLabel=null;statRows=null;skillRows=null;
        JSONObject h=wizard.optJSONObject("hero");
        LinearLayout rulesCard=card(body);label(rulesCard,"Масштаб героя",20,TEXT,true);
        String[] presetIds={"novice","experienced","legendary"};String[] presetNames={"Начинающий · 8/6 очков","Опытный · 15/12 очков","Легендарный · 25/20 очков"};
        Spinner power=new Spinner(this);power.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,presetNames));rulesCard.addView(power);
        int p0=Arrays.asList(presetIds).indexOf(preset());power.setSelection(Math.max(0,p0));
        power.setOnItemSelectedListener(new android.widget.AdapterView.OnItemSelectedListener(){
            public void onNothingSelected(android.widget.AdapterView<?> a){}
            public void onItemSelected(android.widget.AdapterView<?> a,View v,int pos,long id){try{wizard.put("preset",presetIds[pos]);budgets();}catch(Exception ignored){}}
        });
        label(rulesCard,"Правила кампании",20,TEXT,true);
        EditText rules=field(rulesCard,"","Укажи кубы, сложность, бой, развитие…",s(wizard,"rules"),5);
        LinearLayout stats=card(body);label(stats,"Характеристики",20,TEXT,true);
        statBudgetLabel=label(stats,"",13,ACCENT,true);statRows=new ArrayList<>();numberRows(stats,h.optJSONObject("stats"),false,statRows);
        LinearLayout skills=card(body);label(skills,"Навыки",20,TEXT,true);skillBudgetLabel=label(skills,"",13,ACCENT,true);skillRows=new ArrayList<>();numberRows(skills,h.optJSONObject("skills"),false,skillRows);budgets();
        LinearLayout resources=card(body);label(resources,"Ресурсы",20,TEXT,true);label(resources,"Название  ·  Сейчас  ·  Максимум",12,MUTED,false);resourceRows=new ArrayList<>();numberRows(resources,h.optJSONObject("resources"),true,resourceRows);
        LinearLayout items=card(body);label(items,"Инвентарь",20,TEXT,true);StringBuilder existing=new StringBuilder();JSONArray old=h.optJSONArray("inventory");for(int i=0;i<old.length();i++)existing.append(old.optString(i)).append("\n");
        EditText inventory=field(items,"","Один предмет на строку",existing.toString().trim(),3);
        Runnable saveForm=()->{try{
            JSONArray inv=new JSONArray();for(String v:val(inventory).split("\n"))if(!v.trim().isEmpty())inv.put(v.trim());
            h.put("stats",readRows(statRows,false)).put("skills",readRows(skillRows,false)).put("resources",readRows(resourceRows,true)).put("inventory",inv);wizard.put("rules",val(rules));
        }catch(Exception e){throw new IllegalArgumentException(e);}};
        btn(footer,"Создать кампанию",true,()->{
            try{saveForm.run();rememberWizard(3);checkField("rules",rules);JSONObject data=new JSONObject(wizard.toString());
                task("Создание локальной кампании…",()->{result("validate_create",data);return result("create",data);},c->{wizardDraft().edit().clear().apply();active=s(c,"id");current=c;draftText="";draftKind="play";game(c);});}
            catch(Exception e){note("Проверь названия, остаток очков и допустимые максимумы ресурсов.",true);}
        });
        btn(footer,"Назад",false,()->{try{saveForm.run();rememberWizard(2);wizardHero();}catch(Exception e){note("Проверь заполнение характеристик.",true);}});
    }
    boolean ready(){return profile.getBoolean("tested",false)&&(!"local".equals(profile.getString("mode",""))||(!localUri().isEmpty()&&localUri().equals(profile.getString("tested_uri",""))));}
    String localUri(){return getSharedPreferences("MainActivity",MODE_PRIVATE).getString("uri","");}
    String localName(){return getSharedPreferences("MainActivity",MODE_PRIVATE).getString("name","Локальный GGUF");}
    void connection(){
        if(composer!=null)draftText=val(composer);
        frame(1,"Ведущий","Один мастер — сменная модель. Механика и память остаются на телефоне.",true);
        LinearLayout status=card(body);label(status,ready()?"Соединение проверено":"Мастер не подключён",19,ready()?ACCENT:TEXT,true);
        if(ready())label(status,profile.getString("label",""),14,MUTED,false);
        LinearLayout api=card(body);label(api,"Через API",21,TEXT,true);label(api,"Введите ключ, выберите модель и нажмите «Проверить и подключить». Тест отправляет только проверочную фразу.",14,MUTED,false);
        String[] providers={"OpenRouter","DeepSeek","OpenAI","Другой совместимый API"};
        Spinner provider=new Spinner(this);ArrayAdapter<String> pa=new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,providers);provider.setAdapter(pa);api.addView(provider);
        String oldBase=profile.getString("base","https://openrouter.ai/api/v1");int pi=oldBase.contains("openrouter.ai")?0:oldBase.contains("deepseek.com")?1:oldBase.contains("api.openai.com")?2:3;provider.setSelection(pi);
        EditText endpoint=field(api,"Адрес API","https://…/v1",oldBase,1);
        EditText model=field(api,"Модель","Точный ID модели или выбери из списка",profile.getString("model",""),1);
        String stored="";try{stored=RpgVault.read(profile);}catch(Exception ignored){}
        EditText key=field(api,"API-ключ","Вставьте ключ сервиса",stored,1);key.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_PASSWORD);
        final int[] previous={pi};
        provider.setOnItemSelectedListener(new android.widget.AdapterView.OnItemSelectedListener(){
            public void onNothingSelected(android.widget.AdapterView<?> a){}
            public void onItemSelected(android.widget.AdapterView<?> a,View v,int pos,long id){
                if(pos==previous[0])return;previous[0]=pos;
                if(pos<3)endpoint.setText(new String[]{"https://openrouter.ai/api/v1","https://api.deepseek.com/v1","https://api.openai.com/v1"}[pos]);
                model.setText("");key.setText("");
            }});
        btn(api,"Получить список моделей",false,()->{
            String b=val(endpoint),k=val(key);
            task("Запрос списка моделей…",()->RpgApi.models(b,k),ids->new AlertDialog.Builder(this).setTitle("Модель ведущего").setItems(ids,(d,i)->model.setText(ids[i])).setNegativeButton("Отмена",null).show());
        });
        gap(api,10);label(api,"Бюджет ответа (токены)",14,MUTED,true);
        int[] budgets={2048,4096,8192,16384,32768};
        String[] budgetNames={"2 048 — малый","4 096 — умеренный","8 192 — стандарт","16 384 — большой","32 768 — расширенный"};
        Spinner budget=new Spinner(this);budget.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,budgetNames));api.addView(budget);
        int selectedBudget=2;for(int i=0;i<budgets.length;i++)if(budgets[i]==profile.getInt("output_budget",8192))selectedBudget=i;budget.setSelection(selectedBudget);
        label(api,"Это верхний предел одного ответа, включая рассуждения, если провайдер учитывает их. Выбирай допустимое для своей модели значение. Повторный запрос может расходовать токены.",13,MUTED,false);
        btn(api,"Сохранить бюджет ответа",false,()->{profile.edit().putInt("output_budget",budgets[budget.getSelectedItemPosition()]).apply();note("Бюджет сохранён. Повторная проверка API не нужна.",false);});
        CheckBox consent=new CheckBox(this);consent.setTextColor(TEXT);consent.setText("Разрешаю отправлять контекст этой игры выбранному API");consent.setChecked(profile.getBoolean("consent",false));api.addView(consent);
        btn(api,"Проверить и подключить",true,()->{
            if(!consent.isChecked()){note("Подтверди передачу контекста выбранному сервису.",true);return;}
            String b=val(endpoint),m=val(model),k=val(key);int selectedCap=budgets[budget.getSelectedItemPosition()];
            if(m.isEmpty()){note("Сначала выбери модель.",true);return;}
            task("Проверка API: ждём реального ответа модели…",()->{
                String normalized=RpgApi.base(b);String reply=RpgApi.chat(normalized,m,k,"Ответь кратко.","Ответь NPR_OK",1024,false);
                if(reply.trim().isEmpty())throw new IOException("empty_content");
                RpgVault.store(profile,k);
                if(!profile.edit().putString("base",normalized).putString("model",m).putString("mode","api").putString("label",m).putInt("output_budget",selectedCap).putBoolean("tested",true).putBoolean("consent",true).commit())throw new IOException("preferences");
                return reply;
            },reply->{connection();note("API проверен: модель действительно ответила. Ведущий готов к игре.",false);});
        });
        LinearLayout local=card(body);label(local,"На устройстве · GGUF",21,TEXT,true);label(local,localUri().isEmpty()?"Скачай или импортируй модель. Интернет не нужен после установки.":localName(),14,MUTED,false);
        btn(local,"Открыть каталог моделей",false,()->{backFromCatalog=true;Intent i=new Intent(this,MainActivity.class);i.putExtra("open_models",true);startActivity(i);});
        btn(local,"Проверить локального ведущего",true,()->{
            String u=localUri();if(u.isEmpty()){note("Сначала установи или выбери GGUF.",true);return;}
            task("Тест локальной модели…",()->{
                String answer=localChat("Краткий тест.","Ответь NPR_OK",256);
                profile.edit().putString("mode","local").putString("label",localName()).putString("tested_uri",localUri()).putBoolean("tested",true).commit();return answer;
            },r->{connection();note("Локальная модель ответила и выбрана.",false);});
        });
        if(!active.isEmpty())btn(footer,"Вернуться в игру",false,()->openGame(active));
    }
    String localChat(String system,String user,int limit)throws Exception{
        String u=localUri();if(u.isEmpty())throw new IOException("no_model");
        Uri uri=Uri.parse(u);ParcelFileDescriptor file;
        if("content".equals(uri.getScheme()))file=getContentResolver().openFileDescriptor(uri,"r");
        else if("file".equals(uri.getScheme())){
            File f=new File(uri.getPath()).getCanonicalFile(), dir=new File(getNoBackupFilesDir(),"models").getCanonicalFile();
            if(!dir.equals(f.getParentFile())||!f.getName().endsWith(".gguf")||!f.isFile())throw new IOException("model_missing");
            file=ParcelFileDescriptor.open(f,ParcelFileDescriptor.MODE_READ_ONLY);
        }else throw new IOException("model_missing");
        try(ParcelFileDescriptor fd=file){
            if(fd==null)throw new IOException("model_missing");
            int window=getSharedPreferences("MainActivity",MODE_PRIVATE).getInt("window",8192);
            byte[] answer=LocalQwen.generateChat(fd.getFd(),Campaign.clean(system).getBytes(StandardCharsets.UTF_8),Campaign.clean(user).getBytes(StandardCharsets.UTF_8),limit,window,4,0.5f);
            if(answer==null)throw new IOException("empty_content");return MainActivity.sanitizeReply(new String(answer,StandardCharsets.UTF_8));
        }
    }
    String ask(JSONObject packet,int limit)throws Exception{
        String system=s(packet,"system"),user=s(packet,"user");
        if("api".equals(profile.getString("mode",""))){
            if(!profile.getBoolean("consent",false))throw new IOException("consent_required");
            String endpoint=profile.getString("base",""),model=profile.getString("model",""),key=RpgVault.read(profile);
            int cap=Math.max(2048,Math.min(profile.getInt("output_budget",8192),32768));
            int initial=Math.min(cap,Math.max(256,limit));
            try{return RpgApi.chat(endpoint,model,key,system,user,initial,true);}
            catch(IOException e){
                String message=e.getMessage()==null?"":e.getMessage();
                // Only output exhaustion warrants automatic retry; never retry quota,
                // auth or context failures. Keep the same input and saved dice.
                if(!message.startsWith("truncated_output_")||initial>=cap)throw e;
                int next=cap;
                return RpgApi.chat(endpoint,model,key,system,user,next,true);
            }
        }
        return localChat(system,user,Math.min(limit,2048));
    }
    void openGame(String id){boolean same=id.equals(active);active=id;task("Открытие кампании…",()->result("get",j("id",id)),c->{current=c;if(!same||!s(c,"pending_action").isEmpty()){draftText=s(c,"pending_action");draftKind=s(c,"pending_kind");}game(c);});}
    void game(JSONObject c){
        current=c;active=s(c,"id");JSONObject h=c.optJSONObject("hero");
        frame(4,s(c,"title"),s(h,"name")+(s(c,"location").isEmpty()?"":"  ·  "+s(c,"location")),false);
        LinearLayout nav=row();header.addView(nav);
        btn(nav,"‹ Игры",false,this::library,new LinearLayout.LayoutParams(0,dp(43),1));
        btn(nav,"Лист героя",false,()->sheet(c),new LinearLayout.LayoutParams(0,dp(43),1));
        btn(nav,"Мастер",false,this::connection,new LinearLayout.LayoutParams(0,dp(43),1));
        JSONObject resources=h.optJSONObject("resources");Iterator<String> keys=resources.keys();StringBuilder state=new StringBuilder();
        while(keys.hasNext()){String k=keys.next();JSONObject v=resources.optJSONObject(k);if(state.length()>0)state.append("   ·   ");state.append(k).append(" ").append(v.optInt("value")).append("/").append(v.optInt("max"));}
        if(state.length()>0)label(header,state.toString(),13,ACCENT,false);
        if("guided".equals(s(c,"story_mode")))label(header,c.optBoolean("story_ready")?"Сюжетная модель подготовлена":"Мастер разработает мир и сюжет перед первой сценой",12,MUTED,false);
        JSONArray turns=c.optJSONArray("turns");
        if(turns.length()==0){LinearLayout intro=card(body);label(intro,"Начало истории",20,ACCENT,true);String start=s(c,"initial");label(intro,start.isEmpty()?"Кампания создана. Начни историю или введи первое действие.":start,17,TEXT,false);
            if(s(c,"pending_action").isEmpty())btn(intro,"Начать историю",true,()->{
                String a="Открой первую сцену кампании. Не принимай решений за моего персонажа.";
                if(ready())send(active,a,"play");else task("Сохранение начала истории…",()->result("begin",j("id",active,"action",a,"kind","play")),p->connection());});
        }
        else{
            if(turns.length()>12)btn(body,"Открыть всю хронику",false,()->history(c));
            for(int i=Math.max(0,turns.length()-12);i<turns.length();i++){
                JSONObject t=turns.optJSONObject(i);LinearLayout scene=card(body);
                label(scene,"ХОД "+t.optInt("n")+("ooc".equals(s(t,"kind"))?" · ВНЕ ИГРЫ":""),11,ACCENT,true);gap(scene,6);
                label(scene,"Ты  ·  "+s(t,"player"),14,MUTED,false);gap(scene,12);
                JSONArray checks=t.optJSONArray("checks");
                if(checks!=null)for(int q=0;q<checks.length();q++){
                    JSONObject r=checks.optJSONObject(q);String check=s(r,"reason")+"  ·  "+s(r,"formula")+" "+r.optJSONArray("rolls")+"  "+(r.optInt("modifier")>=0?"+":"")+r.optInt("modifier")+" = "+r.optInt("total")+" / "+r.optInt("target");
                    label(scene,check,14,ACCENT,true);label(scene,r.optBoolean("success")?"Успех":"Неудача",13,MUTED,false);gap(scene,8);
                }
                TextView prose=label(scene,s(t,"scene"),17,TEXT,false);prose.setLineSpacing(dp(5),1.12f);
            }
        }
        if(!ready()){btn(footer,"Подключить ведущего",true,this::connection);}
        LinearLayout compose=col();compose.setBackground(bg(SURFACE,16,LINE));compose.setPadding(dp(10),dp(5),dp(10),dp(10));footer.addView(compose);
        final Switch mode=new Switch(this);mode.setText("Обращение к мастеру вне игры");mode.setTextColor(MUTED);mode.setChecked("ooc".equals(draftKind));compose.addView(mode);
        String pending=s(c,"pending_action");
        composer=field(compose,"","Что ты делаешь или говоришь?",pending.isEmpty()?draftText:pending,2);
        if(!pending.isEmpty()){composer.setEnabled(false);mode.setEnabled(false);label(compose,"Незавершённая заявка сохранена. Повтор не меняет уже выпавшие кости.",12,ACCENT,false);}
        btn(compose,pending.isEmpty()?"Отправить ход":"Повторить отправку",true,()->{
            draftText=val(composer);draftKind=mode.isChecked()?"ooc":"play";
            if(draftText.isEmpty()){note("Введи действие или реплику.",true);return;}
            if(!ready()){final String id=active,a=draftText,k=draftKind;
                task("Сохранение заявки…",()->result("begin",j("id",id,"action",a,"kind",k)),p->{connection();note("Заявка сохранена. Подключи ведущего и вернись к игре.",false);});return;}
            send(active,draftText,draftKind);
        });
        if(!pending.isEmpty())btn(compose,"Отменить незавершённую заявку",false,()->task("Проверка заявки…",()->result("discard",j("id",active)),v->{draftText="";game(v);}));
        scroll.post(()->scroll.fullScroll(View.FOCUS_DOWN));
    }
    void send(String id,String action,String kind){
        task("Мастер оценивает действие. Телефон сохраняет состояние…",()->{
            try{
                JSONObject packet=result("begin",j("id",id,"action",action,"kind",kind));String nonce=s(packet,"id");
                if("story".equals(s(packet,"phase"))){String story=ask(packet,5000);packet=result("story",j("id",id,"nonce",nonce,"raw",story));}
                if("plan".equals(s(packet,"phase"))){
                    String checks=ask(packet,1800);
                    packet=result("plan",j("id",id,"nonce",nonce,"raw",checks));
                }
                String scene=ask(packet,4096);
                return j("state",result("finish",j("id",id,"nonce",nonce,"raw",scene)),"error","");
            }catch(Exception e){return j("state",result("get",j("id",id)),"error",error(e));}
        },response->{
            JSONObject c=response.optJSONObject("state");
            if(s(response,"error").isEmpty()){draftText="";draftKind="play";game(c);}
            else{draftText=s(c,"pending_action");draftKind=s(c,"pending_kind");game(c);note(s(response,"error"),true);}
        });
    }
    void sheet(JSONObject c){
        JSONObject h=c.optJSONObject("hero");frame(5,s(h,"name"),"Лист персонажа · текущее состояние",false);
        LinearLayout bio=card(body);label(bio,"Личность",20,TEXT,true);label(bio,s(h,"bio"),16,MUTED,false);
        JSONObject hd=c.optJSONObject("hero_details");if(hd!=null)for(int i=0;i<HERO_KEYS.length;i++){String value=s(hd,HERO_KEYS[i]);if(!value.isEmpty()){gap(bio,8);label(bio,HERO_LABELS[i],13,ACCENT,true);label(bio,value,15,TEXT,false);}}
        for(String kind:new String[]{"stats","skills","resources"}){
            LinearLayout card=card(body);label(card,kind.equals("stats")?"Характеристики":kind.equals("skills")?"Навыки":"Ресурсы",20,TEXT,true);
            JSONObject o=h.optJSONObject(kind);Iterator<String> keys=o.keys();if(!keys.hasNext())label(card,"Не заданы",14,MUTED,false);
            while(keys.hasNext()){String k=keys.next();if(kind.equals("resources")){JSONObject r=o.optJSONObject(k);label(card,k+"     "+r.optInt("value")+" / "+r.optInt("max"),16,TEXT,false);}else label(card,k+"     "+o.optInt(k),16,TEXT,false);gap(card,4);}
        }
        for(String k:new String[]{"inventory","conditions"}){LinearLayout cc=card(body);label(cc,k.equals("inventory")?"Инвентарь":"Состояние",20,TEXT,true);JSONArray a=h.optJSONArray(k);if(a==null||a.length()==0)label(cc,"Нет записей",14,MUTED,false);else for(int i=0;i<a.length();i++)label(cc,a.optString(i),16,TEXT,false);}
        LinearLayout settings=card(body);label(settings,"Кампания",20,TEXT,true);label(settings,"Прошло игровых минут: "+c.optLong("minutes"),14,MUTED,false);label(settings,s(c,"rules"),15,TEXT,false);
        btn(settings,"Хроника",false,()->history(c));btn(settings,"Поиск по истории",false,()->searchHistory(c));btn(settings,"Экспорт сохранения",false,()->export(c));btn(settings,"Удалить кампанию",false,()->delete(c));
        btn(footer,"Вернуться в игру",true,()->game(c));
    }
    void history(JSONObject c){
        frame(6,"Хроника",s(c,"title"),false);
        JSONArray a=c.optJSONArray("turns");if(a.length()==0)label(body,"Нет сыгранных ходов.",16,MUTED,false);
        for(int i=0;i<a.length();i++){JSONObject t=a.optJSONObject(i);LinearLayout cc=card(body);label(cc,"Ход "+t.optInt("n"),13,ACCENT,true);label(cc,s(t,"player"),14,MUTED,false);gap(cc,6);label(cc,s(t,"scene"),16,TEXT,false);}
        btn(footer,"Назад к игре",true,()->game(c));
    }
    void searchHistory(JSONObject c){
        frame(7,"Поиск в памяти",s(c,"title"),false);
        EditText query=field(body,"Запрос","Имя, предмет, событие или смысл…","",1);
        LinearLayout found=col();body.addView(found);
        btn(footer,"Найти",true,()->{
            String q=val(query);if(q.isEmpty()){note("Введи поисковый запрос.",true);return;}
            task("Поиск по сохранённой истории…",()->new JSONArray(py("search",j("id",s(c,"id"),"query",q))),a->{
                found.removeAllViews();if(a.length()==0)label(found,"Совпадений пока нет.",15,MUTED,false);
                for(int i=0;i<a.length();i++){JSONObject t=a.optJSONObject(i);LinearLayout cc=card(found);label(cc,"Ход "+t.optInt("n"),13,ACCENT,true);label(cc,s(t,"player"),14,MUTED,false);label(cc,s(t,"scene"),16,TEXT,false);}
            });
        });
        btn(footer,"Назад",false,()->sheet(c));
    }
    void tools(){
        frame(2,"Перенос и инструменты","GitHub не требуется для новых игр.",true);
        LinearLayout c=card(body);label(c,"Резервная копия NPR RPG",20,TEXT,true);label(c,"Восстанови сохранённую кампанию версии 3 с устройства. Архив содержит и закрытые данные ведущего.",14,MUTED,false);
        btn(c,"Импортировать сохранение",true,()->{Intent i=new Intent(Intent.ACTION_OPEN_DOCUMENT);i.setType("application/json");i.addCategory(Intent.CATEGORY_OPENABLE);startActivityForResult(i,IMPORT);});
        LinearLayout mem=card(body);label(mem,"Смысловая память · E5",20,TEXT,true);label(mem,"Отдельный локальный энкодер для поиска в полной истории. Пока он не установлен, действует поиск по словам.",14,MUTED,false);
        btn(mem,"Установить / проверить E5",false,()->task("Загрузка закреплённой E5 и проверка ONNX. Нужен интернет только при установке…",()->result("install_memory",j()),x->note("E5 установлена и прошла проверочный запуск.",false)));
        LinearLayout legacy=card(body);label(legacy,"Оригинальный NPR и старые кампании",20,TEXT,true);
        label(legacy,"Отдельный прежний клиент: GitHub, импорт Шики, E5 и старые ZIP-сохранения. Новая универсальная игра не использует оригинальные правила Шики.",14,MUTED,false);
        btn(legacy,"Открыть инструменты NPR",false,()->startActivity(new Intent(this,MainActivity.class)));
    }
    void export(JSONObject c){exportId=s(c,"id");Intent i=new Intent(Intent.ACTION_CREATE_DOCUMENT);i.setType("application/json");i.addCategory(Intent.CATEGORY_OPENABLE);i.putExtra(Intent.EXTRA_TITLE,"NPR-"+exportId+".json");startActivityForResult(i,EXPORT);}
    void delete(JSONObject c){new AlertDialog.Builder(this).setTitle("Удалить кампанию?").setMessage(s(c,"title")+" и все ходы будут удалены. Сначала можно экспортировать сохранение.").setNegativeButton("Отмена",null).setPositiveButton("Удалить",(d,w)->task("Удаление…",()->result("delete",j("id",s(c,"id"))),r->library())).show();}
    @Override protected void onActivityResult(int request,int result,Intent data){
        super.onActivityResult(request,result,data);if(result!=RESULT_OK||data==null||data.getData()==null)return;Uri uri=data.getData();
        if(request==EXPORT){String id=exportId;task("Экспорт сохранения…",()->{
            byte[] b=py("backup",j("id",id)).getBytes(StandardCharsets.UTF_8);
            try(OutputStream out=getContentResolver().openOutputStream(uri,"w")){if(out==null)throw new IOException("export_open");out.write(b);}return true;
        },x->note("Резервная копия сохранена.",false));}
        if(request==IMPORT){task("Проверка и восстановление…",()->{
            try(InputStream in=getContentResolver().openInputStream(uri);ByteArrayOutputStream out=new ByteArrayOutputStream()){
                if(in==null)throw new IOException("import_open");byte[] b=new byte[16384];int n;while((n=in.read(b))!=-1){if(out.size()+n>64*1024*1024)throw new IOException("backup_limit");out.write(b,0,n);}
                return result("restore",j("data",new JSONObject(new String(out.toByteArray(),StandardCharsets.UTF_8))));
            }
        },c->{current=c;active=s(c,"id");game(c);});}
    }
    @Override protected void onResume(){super.onResume();if(backFromCatalog){backFromCatalog=false;connection();}}
    @Override public void onBackPressed(){if(busy){note("Операция выполняется. Данные не будут потеряны при закрытии приложения.",false);return;}
        if(page==5||page==6||page==7){game(current);return;}if(page==1&&!active.isEmpty()){openGame(active);return;}if(page==3){if(step==3)wizardHero();else if(step==2)wizardWorld();else library();return;}if(page!=0)library();else super.onBackPressed();}
    @Override protected void onDestroy(){destroyed=true;worker.shutdown();super.onDestroy();}
}
