In the telecommunication domain, especially clients and organizations working with SIP technology and their related solutions face one issue predominantly i.e to test their application/business logic and to make sure that they are platform independent and flexible enough to adapt any other platform or its supportabilities.

Usually organization get licensed SIP phone - softphone software such as Brio, Mizu etc, but the issue faced by them is about flexibility. For example if they want to handle any custom header which is expected as the Softphone will be behaving as the A# party or the origin party, the licensed softphone will not be supporting it.  Even if a support is raised, then the issue comes with is, it either takes a lot of time to implement such custom requirement or it may not be supported at all.  

This is one of the major issue faced by the developers and testers in the telecom domain.  

To overcome this issue, I propose to develop a lightweight, open-source SIP softphone that can be easily customized to meet the specific needs of the users.  

Now, the alternative way to  overcome this issue is to use commondline base SIPP which is simulator UAC, and UAS through which majorly all developers or testers overcome this issue.  

But the issue with this is, it is commandline based and it is not user friendly. And also using command line based software is not possible to test IVR scenarios as one cannot hear the announcement in run time.

So the idea is, to develop a opensource SIP softphone which is user friendly and can be used to test IVR scenarios as well and which would also support command line so that can be used for performance testing and flexible enough to suppoort any additional headers or messages as and when required.