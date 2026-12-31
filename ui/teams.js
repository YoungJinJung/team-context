const teamsStatus=document.getElementById('teams-status');
const teamsTeam=document.getElementById('teams-team');
const teamsResults=document.getElementById('teams-results');
const teamsMessages=document.getElementById('teams-messages');
const teamsMessageResults=document.getElementById('teams-message-results');
let teamsMessagesEnabled=false;
let teamsRequest=0;
let teamsSelected=null;
function clearTeamsMessages(){
    teamsSelected=null;
    teamsMessages.hidden=true;
    teamsMessageResults.replaceChildren();
    document.getElementById('teams-message-channel').textContent='';
}
async function checkTeams(){
    try{
        const response=await fetch('/api/teams/status');
        const data=await response.json();
        if(!response.ok)throw Error(data.error);
        teamsMessagesEnabled=data.messagesEnabled===true;
        teamsStatus.textContent=data.connected?'Teams 인증 완료':'Teams 미연결';
        document.getElementById('teams-connect').hidden=data.connected;
        document.getElementById('teams-disconnect').hidden=!data.connected;
        document.getElementById('teams-preview').hidden=!data.connected;
        if(!data.connected){
            teamsRequest++;
            teamsTeam.replaceChildren();
            teamsResults.replaceChildren();
            clearTeamsMessages();
        }
    }catch{teamsStatus.textContent='연결 상태를 확인할 수 없습니다.'}
}
document.getElementById('teams-connect').addEventListener('click',async()=>{try{const response=await fetch('/api/teams/start',{method:'POST'});const data=await response.json();if(!response.ok)throw Error(data.error);const url=new URL(data.url);if(url.origin!=='https://login.microsoftonline.com')throw Error('인증 주소가 올바르지 않습니다.');location.assign(url.href)}catch(error){teamsStatus.textContent=error.message}});
document.getElementById('teams-disconnect').addEventListener('click',async()=>{teamsRequest++;clearTeamsMessages();try{const response=await fetch('/api/teams/disconnect',{method:'POST'});const data=await response.json();if(!response.ok)throw Error(data.error);await checkTeams()}catch(error){teamsStatus.textContent=error.message}});
teamsTeam.addEventListener('change',()=>{
    teamsRequest++;
    teamsResults.replaceChildren();
    clearTeamsMessages();
});
document.getElementById('teams-load').addEventListener('click',async()=>{
    const request=++teamsRequest;
    teamsResults.replaceChildren();
    clearTeamsMessages();
    try{
        const response=await fetch('/api/teams/list');
        const data=await response.json();
        if(request!==teamsRequest)return;
        if(!response.ok)throw Error(data.error);
        teamsTeam.replaceChildren();
        for(const team of data.items){
            const option=document.createElement('option');
            option.value=team.id;
            option.textContent=team.name;
            teamsTeam.append(option);
        }
        teamsStatus.textContent=`${data.items.length}개 팀을 불러왔습니다.`;
    }catch(error){if(request===teamsRequest)teamsStatus.textContent=error.message}
});
document.getElementById('teams-channels').addEventListener('click',async()=>{
    const request=++teamsRequest;
    teamsResults.replaceChildren();
    clearTeamsMessages();
    try{
        const team=teamsTeam.value;
        if(!team)throw Error('먼저 팀을 선택하세요.');
        const query=new URLSearchParams({team});
        const response=await fetch('/api/teams/channels?'+query);
        const data=await response.json();
        if(request!==teamsRequest)return;
        if(!response.ok)throw Error(data.error);
        for(const channel of data.items){
            const li=document.createElement('li');
            li.textContent=channel.name;
            if(teamsMessagesEnabled&&channel.standard===true){
                const button=document.createElement('button');
                button.type='button';
                button.textContent='메시지 미리보기';
                button.setAttribute('aria-label',channel.name+' 메시지 미리보기');
                button.addEventListener('click',()=>previewTeamsMessages(team,channel));
                const collect=document.createElement('button');
                collect.type='button';
                collect.textContent='비공개 수집';
                collect.setAttribute('aria-label',channel.name+' 메시지 비공개 수집');
                collect.addEventListener('click',()=>collectTeamsChannel(team,channel,collect));
                li.append(' ',button,' ',collect);
            }
            teamsResults.append(li);
        }
        teamsStatus.textContent=`${data.items.length}개 채널을 불러왔습니다.`;
    }catch(error){if(request===teamsRequest)teamsStatus.textContent=error.message}
});
async function previewTeamsMessages(team,channel){
    const request=++teamsRequest;
    clearTeamsMessages();
    try{
        const query=new URLSearchParams({team,channel:channel.id});
        const response=await fetch('/api/teams/messages?'+query);
        const data=await response.json();
        if(request!==teamsRequest)return;
        if(!response.ok)throw Error(data.error);
        document.getElementById('teams-message-channel').textContent=channel.name;
        teamsSelected={team,channel:channel.id};
        for(const item of data.items){
            const li=document.createElement('li');
            li.textContent=item.text;
            if(item.id){
                const button=document.createElement('button');
                const replies=document.createElement('ul');
                replies.hidden=true;
                button.type='button';
                button.textContent='답글 미리보기';
                button.addEventListener('click',()=>previewTeamsReplies(team,channel.id,item.id,button,replies));
                li.append(' ',button,replies);
            }
            teamsMessageResults.append(li);
        }
        teamsMessages.hidden=false;
        teamsStatus.textContent=`${data.items.length}개 메시지를 불러왔습니다.`;
    }catch(error){if(request===teamsRequest)teamsStatus.textContent=error.message}
}
async function previewTeamsReplies(team,channel,message,button,list){
    const request=teamsRequest;
    button.disabled=true;
    list.hidden=true;
    list.replaceChildren();
    try{
        const query=new URLSearchParams({team,channel,message});
        const response=await fetch('/api/teams/replies?'+query);
        const data=await response.json();
        if(request!==teamsRequest)return;
        if(!response.ok)throw Error(data.error);
        for(const item of data.items){
            const li=document.createElement('li');
            li.textContent=item.text;
            list.append(li);
        }
        list.hidden=data.items.length===0;
        teamsStatus.textContent=`답글 ${data.items.length}개를 불러왔습니다. 첫 페이지에서 최대 20개를 표시합니다.`;
    }catch(error){if(request===teamsRequest)teamsStatus.textContent=error.message}
    finally{button.disabled=false}
}
async function collectTeamsChannel(team,channel,button){
    const request=teamsRequest;
    button.disabled=true;
    try{
        const response=await fetch('/api/teams/private/collect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({team,channel:channel.id})});
        const data=await response.json();
        if(request!==teamsRequest)return;
        if(!response.ok)throw Error(data.error);
        teamsStatus.textContent=`${channel.name}에서 ${data.count}개 비공개 메시지를 로컬에 수집했습니다. 메시지 미리보기에서 검색할 수 있습니다.`;
    }catch(error){if(request===teamsRequest)teamsStatus.textContent=error.message}finally{button.disabled=false}
}
document.getElementById('teams-private-search').addEventListener('click',async e=>{
    if(!teamsSelected)return;
    const request=++teamsRequest,selected=teamsSelected;
    teamsMessageResults.replaceChildren();
    e.target.disabled=true;
    try{
        const query=new URLSearchParams({...selected,q:document.getElementById('teams-private-query').value});
        const response=await fetch('/api/teams/private/search?'+query);
        const data=await response.json();
        if(request!==teamsRequest)return;
        if(!response.ok)throw Error(data.error);
        for(const item of data.items){
            let url;try{url=new URL(item.url)}catch{continue}
            if(url.protocol!=='https:'||url.hostname!=='teams.microsoft.com')continue;
            const li=document.createElement('li'),link=document.createElement('a');
            link.href=url.href;link.textContent=item.text;link.rel='noopener noreferrer';
            li.append(link);teamsMessageResults.append(li);
        }
        teamsStatus.textContent=`${data.items.length}개 비공개 메시지를 찾았습니다.`;
    }catch(error){if(request===teamsRequest)teamsStatus.textContent=error.message}finally{e.target.disabled=false}
});
checkTeams();
